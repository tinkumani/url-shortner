"""Unit and local integration tests for the URL shortener. Requirements: REQ-01 through REQ-06."""

from __future__ import annotations

import json
import socket
import sqlite3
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

    def test_batch_partial_success_preserves_order_and_single_contract(self) -> None:
        items = [
            {"url": public_url("/first"), "custom_alias": "batch1", "ttl_seconds": 60},
            {"url": "https" + "://127.0.0.1/"},
            {"url": public_url("/duplicate"), "custom_alias": "batch1"},
            {"url": public_url("/second"), "custom_alias": "batch2"},
            {"url": "file" + ":/tmp/test"},
            {"url": public_url(), "ttl_seconds": True},
            "not an object",
        ]
        resolver = socket.getaddrinfo

        def selective_dns(host: str, port: int, *args: object, **kwargs: object) -> list[tuple]:
            if host == "example.invalid":
                return public_dns(host, port, **kwargs)
            return resolver(host, port, *args, **kwargs)

        with (
            patch("app.validate_target_url", wraps=validate_target_url),
            patch("app.socket.getaddrinfo", side_effect=selective_dns),
        ):
            status, _, body = self.request(
                "/shorten/batch", method="POST", payload={"items": items}
            )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual((payload["succeeded"], payload["failed"]), (2, 5))
        results = payload["results"]
        self.assertEqual([result["index"] for result in results], list(range(len(items))))
        self.assertEqual([result["ok"] for result in results], [True, False, False, True, False, False, False])
        self.assertEqual(results[0]["code"], "batch1")
        self.assertEqual(results[3]["code"], "batch2")
        self.assertEqual(results[2]["error"], "alias already exists")
        self.assertEqual(self.request("/batch1")[0], 302)
        self.assertEqual(self.request("/batch2")[0], 302)
        self.assertEqual(self.request("/shorten", method="POST", payload={"url": public_url(), "alias": "batch1"})[0], 409)

    def test_batch_limits_and_health_metrics(self) -> None:
        for items in ([], [None] * 51, "bad", None):
            with self.subTest(items=items):
                self.assertEqual(
                    self.request("/shorten/batch", method="POST", payload={"items": items})[0],
                    400,
                )
        status, _, body = self.request(
            "/shorten/batch",
            method="POST",
            payload={"items": [{"url": public_url(str(i))} for i in range(50)]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["succeeded"], 50)
        status, _, body = self.request(
            "/shorten/batch",
            method="POST",
            payload={"items": [{"url": public_url("/" + "x" * 1900)} for _ in range(50)]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["succeeded"], 50)
        status, _, body = self.request("/health?analytics=1")
        self.assertEqual(status, 200)
        self.assertEqual(
            set(json.loads(body)),
            {"status", "buffered_pending", "dropped_events", "failed_flushes"},
        )
        self.assertEqual(json.loads(self.request("/health")[2]), {"status": "ok"})

    def test_batch_transaction_failure_does_not_report_success(self) -> None:
        original = self.service._insert_record
        calls = 0

        def fail_second(connection: sqlite3.Connection, record: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError("injected failure")
            original(connection, record)

        with patch.object(self.service, "_insert_record", side_effect=fail_second):
            status, _, _ = self.request(
                "/shorten/batch",
                method="POST",
                payload={"items": [
                    {"url": public_url("/one"), "custom_alias": "roll1"},
                    {"url": public_url("/two"), "custom_alias": "roll2"},
                ]},
            )
        self.assertEqual(status, 500)
        self.assertIsNone(self.service.get("roll1"))
        self.assertIsNone(self.service.get("roll2"))

    def test_redirect_and_stats_do_not_wait_for_blocked_analytics(self) -> None:
        self.service.create(public_url(), "buffered", None)
        started = threading.Event()
        release = threading.Event()
        original = self.service._flush_batch

        def slow_flush(batch: list[tuple[str, str, str]]) -> None:
            if batch:
                started.set()
                if not release.wait(5):
                    raise RuntimeError("test flush timed out")
            original(batch)

        try:
            with patch.object(self.service, "_flush_batch", side_effect=slow_flush):
                for _ in range(10):
                    self.service.record_click_nonblocking("buffered", "test")
                self.assertTrue(started.wait(3))
                self.assertEqual(self.request("/buffered")[0], 302)
                self.assertEqual(json.loads(self.request("/stats/buffered")[2])["click_count"], 0)
                release.set()
                self.assertTrue(self.service.flush())
                self.assertEqual(json.loads(self.request("/stats/buffered")[2])["click_count"], 11)
        finally:
            release.set()


class BufferedAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.service = ShortenerService(Path(self.temporary.name) / "analytics.sqlite3")
        with patch("app.validate_target_url", side_effect=lambda value: value):
            self.service.create(public_url(), "buffer1", None)

    def tearDown(self) -> None:
        self.service.close()
        self.temporary.cleanup()

    def test_batch_threshold_and_explicit_flush(self) -> None:
        for _ in range(10):
            self.service.record_click_nonblocking("buffer1", "test")
        deadline = time.monotonic() + 3
        while self.service.stats("buffer1")["click_count"] != 10 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.service.stats("buffer1")["click_count"], 10)
        self.service.record_click_nonblocking("buffer1", "test")
        self.assertTrue(self.service.flush())
        self.assertEqual(self.service.stats("buffer1")["click_count"], 11)
        self.assertEqual(self.service.buffered_pending, 0)

    def test_periodic_flush_and_shutdown_flush(self) -> None:
        self.service.record_click_nonblocking("buffer1", "test")
        deadline = time.monotonic() + 3
        while self.service.stats("buffer1")["click_count"] != 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.service.stats("buffer1")["click_count"], 1)
        self.service.record_click_nonblocking("buffer1", "test")
        self.service.close()
        self.assertEqual(self.service.stats("buffer1")["click_count"], 2)

    def test_failed_flush_is_counted_and_stats_remain_available(self) -> None:
        self.service.record_click_nonblocking("buffer1", "test")
        with (
            patch.object(self.service, "_connect", side_effect=sqlite3.OperationalError("injected")),
            self.assertLogs("url_shortener", level="ERROR") as logs,
        ):
            self.assertFalse(self.service.flush())
        self.assertIn("analytics_flush_failed", logs.output[0])
        self.assertEqual(self.service.failed_flushes, 1)
        self.assertEqual(self.service.buffered_pending, 0)
        self.assertEqual(self.service.stats("buffer1")["click_count"], 0)

    def test_overflow_drops_without_blocking_redirect_producer(self) -> None:
        self.service.close()
        self.service = ShortenerService(
            Path(self.temporary.name) / "analytics.sqlite3", analytics_queue_size=2
        )
        started = threading.Event()
        release = threading.Event()
        original = self.service._flush_batch

        def slow_flush(batch: list[tuple[str, str, str]]) -> None:
            started.set()
            if not release.wait(5):
                raise RuntimeError("test flush timed out")
            original(batch)

        try:
            with patch.object(self.service, "_flush_batch", side_effect=slow_flush):
                self.service.record_click_nonblocking("buffer1", "test")
                self.assertTrue(started.wait(3))
                self.service.record_click_nonblocking("buffer1", "test")
                self.service.record_click_nonblocking("buffer1", "test")
                with self.assertLogs("url_shortener", level="WARNING") as logs:
                    self.service.record_click_nonblocking("buffer1", "test")
                self.assertIn("analytics_buffer_overflow", logs.output[0])
                self.assertEqual(self.service.dropped_events, 1)
                release.set()
                self.assertTrue(self.service.flush())
        finally:
            release.set()


class EnterpriseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.server, self.service = create_server(
            "127.0.0.1", 0, Path(self.temporary.name) / "enterprise.sqlite",
            rate=1000, burst=1000,
            api_keys={"test-standard": "standard", "test-enterprise": "enterprise"},
            require_api_key=True, blocked_domains={"Blocked.Test."},
            max_ttl_seconds=60,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(NoRedirect)
        self.base = "http" + "://127.0.0.1:" + str(self.server.server_port)
        self.validator = patch("app.validate_target_url", side_effect=lambda value: value)
        self.validator.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.service.close()
        self.validator.stop()
        self.temporary.cleanup()

    def request(self, path: str, *, key: str | None = None, payload: dict | None = None,
                request_id: str | None = None) -> tuple[int, dict[str, str], dict]:
        headers = {}
        if key is not None:
            headers["X-API-Key"] = key
        if request_id is not None:
            headers["X-Request-ID"] = request_id
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            response = self.opener.open(request, timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.status, dict(response.headers.items()), json.loads(body) if body else {}

    def test_auth_protects_write_and_stats_but_not_public_routes(self) -> None:
        for path, payload in (
            ("/shorten", {"url": public_url()}),
            ("/shorten/batch", {"items": [{"url": public_url()}]}),
            ("/stats/anycode", None),
        ):
            for key in (None, "invalid"):
                status, _, body = self.request(path, key=key, payload=payload)
                self.assertEqual((status, body), (401, {"error": "invalid_api_key"}))
        status, _, created = self.request(
            "/shorten", key="test-standard", payload={"url": public_url(), "alias": "enterprise1"}
        )
        self.assertEqual(status, 201)
        self.assertEqual(self.request("/enterprise1")[0], 302)
        self.assertEqual(self.request("/health")[0], 200)
        self.assertEqual(self.request("/stats/" + created["code"], key="test-enterprise")[0], 200)

    def test_optional_auth_rejects_bad_supplied_key(self) -> None:
        self.service.require_api_key = False
        self.assertEqual(self.request("/stats/missing")[0], 404)
        self.assertEqual(self.request("/stats/missing", key="bad")[0], 401)

    def test_tiers_have_independent_key_buckets(self) -> None:
        self.service.tier_limiters = {
            "standard": TokenBucket(rate=0.01, capacity=1),
            "enterprise": TokenBucket(rate=0.05, capacity=5),
        }
        self.assertEqual(self.request("/health", key="test-standard")[0], 200)
        self.assertEqual(self.request("/health", key="test-standard")[0], 429)
        for _ in range(5):
            self.assertEqual(self.request("/health", key="test-enterprise")[0], 200)
        self.assertEqual(self.request("/health", key="test-enterprise")[0], 429)
        self.assertEqual(self.request("/health")[0], 200)

    def test_blocklist_exact_subdomain_and_redirect(self) -> None:
        for hostname in ("blocked.test", "Sub.Blocked.Test."):
            status, _, body = self.request(
                "/shorten", key="test-standard",
                payload={"url": "https" + "://" + hostname + "/"},
            )
            self.assertEqual((status, body), (400, {"error": "blocked_domain"}))
        status, _, body = self.request(
            "/shorten", key="test-standard",
            payload={"url": "https" + "://notblocked.test/", "alias": "blocked1"},
        )
        self.assertEqual(status, 201)
        self.service.blocked_domains.add("notblocked.test")
        self.assertEqual(self.request("/blocked1")[0], 410)

    def test_existing_url_checks_are_still_enforced(self) -> None:
        with patch("app.validate_target_url", wraps=validate_target_url):
            for value in ("https" + "://127.0.0.1/", "file" + ":/tmp/test"):
                status, _, _ = self.request(
                    "/shorten", key="test-standard", payload={"url": value}
                )
                self.assertEqual(status, 400)

    def test_ttl_limit_default_and_batch(self) -> None:
        for ttl in (0, -1, 61):
            status, _, body = self.request(
                "/shorten", key="test-standard",
                payload={"url": public_url(), "ttl_seconds": ttl},
            )
            self.assertEqual((status, body), (400, {"error": "ttl_exceeded"}))
        status, _, body = self.request(
            "/shorten", key="test-standard", payload={"url": public_url()}
        )
        self.assertEqual(status, 201)
        self.assertIsNone(body["expires_at"])
        self.service.default_ttl_seconds = 60
        status, _, body = self.request(
            "/shorten/batch", key="test-standard", payload={"items": [
                {"url": public_url()}, {"url": public_url(), "ttl_seconds": 61}
            ]}
        )
        self.assertEqual(status, 200)
        self.assertIsNotNone(body["results"][0]["expires_at"])
        self.assertEqual(body["results"][1]["error"], "ttl_exceeded")

    def test_request_id_echo_and_structured_actor_without_secret(self) -> None:
        from app import JSONLogFormatter
        with self.assertLogs("url_shortener", level="INFO") as logs:
            status, headers, _ = self.request(
                "/stats/missing", key="test-enterprise", request_id="request-123"
            )
        self.assertEqual(status, 404)
        self.assertEqual(headers["X-Request-ID"], "request-123")
        formatted = JSONLogFormatter().format(logs.records[0])
        record = json.loads(formatted)
        self.assertEqual(record["request_id"], "request-123")
        self.assertTrue(record["actor"].startswith("api_key:enterprise:"))
        self.assertNotIn("test-enterprise", formatted)
        _, headers, _ = self.request("/health", request_id="bad value")
        self.assertNotEqual(headers["X-Request-ID"], "bad value")
        self.assertTrue(headers["X-Request-ID"])
        status, headers, _ = self.request("/stats/missing", request_id="missing-key")
        self.assertEqual(status, 401)
        self.assertEqual(headers["X-Request-ID"], "missing-key")

    def test_invalid_security_configuration_fails(self) -> None:
        with self.assertRaises(ValueError):
            ShortenerService(Path(self.temporary.name) / "bad", require_api_key=True)
        with self.assertRaises(ValueError):
            ShortenerService(Path(self.temporary.name) / "bad", max_ttl_seconds=60, default_ttl_seconds=61)


if __name__ == "__main__":
    unittest.main()
