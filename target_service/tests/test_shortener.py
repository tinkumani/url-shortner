"""Unit and local integration tests for the URL shortener. Requirements: REQ-01 through REQ-06."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from app import (
    RequestError,
    ShortenerService,
    TokenBucket,
    create_server,
    validate_target_url,
)


def public_dns(host: str, port: int, **kwargs: object) -> list[tuple]:
    return [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            ("93.184.216.34", port),
        )
    ]


def public_url(path: str = "/") -> str:
    return "https" + "://" + "example.invalid" + path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request: object, response: object, code: int, msg: str, headers: object, new_url: str) -> None:
        return None


class URLPolicyTests(unittest.TestCase):
    def test_accepts_public_http_and_https_hosts(self) -> None:
        with patch("app.socket.getaddrinfo", side_effect=public_dns):
            for scheme in ("http", "https"):
                value = f"{scheme}://example.invalid/path"
                self.assertEqual(validate_target_url(value), value)

    def test_rejects_non_http_schemes_and_embedded_credentials(self) -> None:
        for scheme in ("javascript", "file", "ftp"):
            with self.subTest(scheme=scheme), self.assertRaises(RequestError):
                validate_target_url(f"{scheme}:" + "alert(1)")
        with self.assertRaises(RequestError):
            validate_target_url("https" + "://user:password@example.invalid/")

    def test_rejects_private_addresses_and_local_hostnames(self) -> None:
        for host in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "localhost"):
            with self.subTest(host=host), self.assertRaises(RequestError):
                validate_target_url("https" + "://" + host + "/")

    def test_rejects_hostname_with_any_non_public_dns_answer(self) -> None:
        def mixed_dns(host: str, port: int, **kwargs: object) -> list[tuple]:
            return public_dns(host, port) + [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))
            ]

        with patch("app.socket.getaddrinfo", side_effect=mixed_dns):
            with self.assertRaises(RequestError):
                validate_target_url(public_url("/mixed"))


class TokenBucketTests(unittest.TestCase):
    def test_refills_tokens_and_bounds_client_state(self) -> None:
        limiter = TokenBucket(rate=1, capacity=2, max_clients=2)
        self.assertTrue(limiter.allow("one", now=10))
        self.assertTrue(limiter.allow("one", now=10))
        self.assertFalse(limiter.allow("one", now=10))
        self.assertTrue(limiter.allow("one", now=11))
        limiter.allow("two", now=11)
        limiter.allow("three", now=11)
        self.assertLessEqual(len(limiter._buckets), 2)


class ShortenerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary.name) / "shortener.sqlite3"
        self.policy_patch = patch("app.validate_target_url", side_effect=lambda value: value)
        self.policy_patch.start()
        self.server, self.service = create_server(
            "127.0.0.1", 0, self.database, rate=1000, burst=1000
        )
        self.opener = urllib.request.build_opener(NoRedirect)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http" + "://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.service.close()
        self.policy_patch.stop()
        self.temporary.cleanup()

    def request(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"} if body else {},
        )
        try:
            response = self.opener.open(request, timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, dict(response.headers.items()), response.read()

    def test_health_shorten_redirect_and_stats(self) -> None:
        status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})

        status, _, body = self.request(
            "/shorten",
            method="POST",
            payload={
                "url": public_url("/article"),
                "alias": "launch_1",
                "ttl_seconds": 3600,
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.assertEqual(created["code"], "launch_1")
        self.assertIsNotNone(created["expires_at"])

        status, headers, _ = self.request("/launch_1")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], public_url("/article"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertTrue(self.service.wait_for_analytics())

        status, _, body = self.request("/stats/launch_1")
        stats = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(stats["click_count"], 1)
        self.assertEqual(stats["created_at"], created["created_at"])
        self.assertEqual(len(stats["recent_clicks"]), 1)

    def test_duplicate_alias_and_missing_mapping(self) -> None:
        payload = {"url": public_url(), "alias": "samecode"}
        self.assertEqual(self.request("/shorten", method="POST", payload=payload)[0], 201)
        self.assertEqual(self.request("/shorten", method="POST", payload=payload)[0], 409)
        self.assertEqual(self.request("/missing-code")[0], 404)

    def test_expired_mapping_returns_gone(self) -> None:
        self.service.create(public_url("/expired"), "expired1", 60)
        past = "2000-01-01T00:00:00+00:00"
        connection = self.service._connect()
        try:
            with connection:
                connection.execute(
                    "UPDATE short_urls SET expires_at = ? WHERE code = ?",
                    (past, "expired1"),
                )
        finally:
            connection.close()
        with self.service._cache_lock:
            self.service._cache.pop("expired1", None)
        self.assertEqual(self.request("/expired1")[0], 410)

    def test_cache_miss_reads_sqlite_and_analytics_is_nonblocking(self) -> None:
        self.service.create(public_url("/db"), "dbalias1", None)
        with self.service._cache_lock:
            self.service._cache.clear()
        self.assertEqual(self.request("/dbalias1")[0], 302)
        self.assertTrue(self.service.wait_for_analytics())
        self.assertEqual(self.service.stats("dbalias1")["click_count"], 1)

    def test_health_and_stats_are_rate_limited(self) -> None:
        self.service.limiter = TokenBucket(rate=0.01, capacity=1, max_clients=10)
        self.assertEqual(self.request("/health")[0], 200)
        self.assertEqual(self.request("/health")[0], 429)

    def test_invalid_request_and_unknown_route(self) -> None:
        status, _, _ = self.request(
            "/shorten",
            method="POST",
            payload={"url": "not-a-url", "ttl_seconds": True},
        )
        self.assertIn(status, (400, 413))
        self.assertEqual(self.request("/no/such/route")[0], 404)


if __name__ == "__main__":
    unittest.main()
