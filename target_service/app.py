"""Greenfield URL shortener with guarded redirects and asynchronous analytics. Requirements: REQ-01 through REQ-06."""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import queue
import re
import secrets
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlsplit


LOG = logging.getLogger("url_shortener")
CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
MAX_BODY_BYTES = 16_384
MAX_URL_LENGTH = 2_048
MAX_TTL_SECONDS = 365 * 24 * 60 * 60
ANALYTICS_QUEUE_SIZE = 10_000
CACHE_SIZE = 10_000
RECENT_CLICKS = 10


class JSONLogFormatter(logging.Formatter):
    """Render structured service logs with a request correlation identifier."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": timestamp(utc_now()),
            "correlation_id": getattr(record, "correlation_id", "system"),
            "event": getattr(record, "event_name", record.getMessage()),
            "level": record.levelname.lower(),
        }
        for field in ("client", "code", "error_type", "dropped_clicks"):
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        if record.exc_info:
            payload["exception"] = record.exc_info[0].__name__
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))


class RequestError(Exception):
    """An expected client-side request error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def validate_target_url(raw_url: str) -> str:
    """Return a normalized safe destination or reject it as an unsafe target."""
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > MAX_URL_LENGTH:
        raise RequestError(400, "url must be a non-empty string within the length limit")
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError as exc:
        raise RequestError(400, "url authority is malformed") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise RequestError(400, "url must use HTTP or HTTPS and include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise RequestError(400, "url credentials are not allowed")
    hostname = parsed.hostname.rstrip(".").lower()
    if (
        hostname == "localhost"
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
    ):
        raise RequestError(400, "local hostnames are not allowed")
    try:
        addresses = [ipaddress.ip_address(hostname)]
    except ValueError:
        try:
            answers = socket.getaddrinfo(
                hostname, port or (443 if parsed.scheme.lower() == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise RequestError(400, "url hostname could not be resolved") from exc
        addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    if not addresses or any(not address.is_global for address in addresses):
        raise RequestError(400, "url resolves to a non-public IP address")
    return raw_url


@dataclass(frozen=True)
class ShortURL:
    code: str
    target_url: str
    created_at: str
    expires_at: str | None
    click_count: int

    def is_expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        expiry = datetime.fromisoformat(self.expires_at)
        return expiry <= (now or utc_now())


class TokenBucket:
    """Thread-safe per-client token bucket with bounded client state."""

    def __init__(
        self,
        rate: float = 1.0,
        capacity: float = 30.0,
        max_clients: int = 20_000,
    ) -> None:
        if (
            not math.isfinite(rate)
            or not math.isfinite(capacity)
            or rate <= 0
            or capacity <= 0
            or max_clients < 1
        ):
            raise ValueError("rate, capacity, and max_clients must be positive")
        self.rate = rate
        self.capacity = capacity
        self.max_clients = max_clients
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, client: str, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._buckets.get(client)
            if bucket is None:
                if len(self._buckets) >= self.max_clients:
                    oldest = min(self._buckets, key=lambda key: self._buckets[key][1])
                    del self._buckets[oldest]
                tokens, updated = self.capacity, current
            else:
                tokens, updated = bucket
                tokens = min(self.capacity, tokens + max(0.0, current - updated) * self.rate)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            self._buckets[client] = (tokens, current)
            return allowed


class ShortenerService:
    """SQLite-backed shortener with a bounded cache and non-blocking analytics."""

    def __init__(
        self,
        database: str | Path,
        *,
        cache_size: int = CACHE_SIZE,
        analytics_queue_size: int = ANALYTICS_QUEUE_SIZE,
        rate: float = 10.0,
        burst: float = 60.0,
        max_clients: int = 20_000,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.cache_size = cache_size
        self._cache: dict[str, ShortURL] = {}
        self._cache_lock = threading.Lock()
        self._analytics: queue.Queue[tuple[str, str, str] | None] = queue.Queue(
            maxsize=analytics_queue_size
        )
        self._closed = False
        self.dropped_clicks = 0
        self._dropped_lock = threading.Lock()
        self.limiter = TokenBucket(rate, burst, max_clients)
        self._initialize_database()
        self._worker = threading.Thread(
            target=self._analytics_worker,
            name="shortener-analytics",
            daemon=True,
        )
        self._worker.start()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS short_urls (
                    code TEXT PRIMARY KEY,
                    target_url TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT,
                    click_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS click_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    clicked_at TEXT NOT NULL,
                    FOREIGN KEY(code) REFERENCES short_urls(code) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_click_events_code_time
                    ON click_events(code, clicked_at DESC);
                """
            )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> ShortURL:
        return ShortURL(
            code=row["code"],
            target_url=row["target_url"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            click_count=row["click_count"],
        )

    def create(self, target_url: str, alias: str | None, ttl_seconds: int | None) -> ShortURL:
        safe_url = validate_target_url(target_url)
        if alias is not None and (
            not isinstance(alias, str) or not CODE_PATTERN.fullmatch(alias)
        ):
            raise RequestError(400, "alias must be 3-32 letters, digits, '_' or '-'")
        if ttl_seconds is not None and (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int)
            or not 1 <= ttl_seconds <= MAX_TTL_SECONDS
        ):
            raise RequestError(400, "ttl_seconds must be an integer within the supported range")
        code = alias or secrets.token_urlsafe(6).replace("-", "_")[:10]
        created = utc_now()
        expires = timestamp(created + timedelta(seconds=ttl_seconds)) if ttl_seconds else None
        record = ShortURL(code, safe_url, timestamp(created), expires, 0)
        try:
            with self._connection() as connection:
                connection.execute(
                    """INSERT INTO short_urls
                       (code, target_url, created_at, expires_at, click_count)
                       VALUES (?, ?, ?, ?, 0)""",
                    (record.code, record.target_url, record.created_at, record.expires_at),
                )
        except sqlite3.IntegrityError as exc:
            raise RequestError(409, "alias already exists") from exc
        self._cache_put(record)
        return record

    def _cache_put(self, record: ShortURL) -> None:
        with self._cache_lock:
            if record.code not in self._cache and len(self._cache) >= self.cache_size:
                self._cache.pop(next(iter(self._cache)))
            self._cache[record.code] = record

    def get(self, code: str) -> ShortURL | None:
        with self._cache_lock:
            record = self._cache.get(code)
        if record is not None:
            return record
        with self._connection() as connection:
            row = connection.execute(
                "SELECT code, target_url, created_at, expires_at, click_count "
                "FROM short_urls WHERE code = ?",
                (code,),
            ).fetchone()
        if row is None:
            return None
        record = self._from_row(row)
        self._cache_put(record)
        return record

    def record_click_nonblocking(self, code: str, correlation_id: str) -> None:
        if self._closed:
            return
        try:
            self._analytics.put_nowait((code, timestamp(utc_now()), correlation_id))
        except queue.Full:
            with self._dropped_lock:
                self.dropped_clicks += 1
                dropped = self.dropped_clicks
            LOG.warning(
                "analytics_queue_full",
                extra={
                    "correlation_id": correlation_id,
                    "event_name": "analytics_queue_full",
                    "dropped_clicks": dropped,
                },
            )

    def _analytics_worker(self) -> None:
        while True:
            item = self._analytics.get()
            try:
                if item is None:
                    return
                code, clicked_at, correlation_id = item
                with self._connection() as connection:
                    connection.execute(
                        "INSERT INTO click_events(code, clicked_at) VALUES (?, ?)",
                        (code, clicked_at),
                    )
                    connection.execute(
                        "UPDATE short_urls SET click_count = click_count + 1 WHERE code = ?",
                        (code,),
                    )
                with self._cache_lock:
                    cached = self._cache.get(code)
                    if cached is not None:
                        self._cache[code] = ShortURL(
                            cached.code,
                            cached.target_url,
                            cached.created_at,
                            cached.expires_at,
                            cached.click_count + 1,
                        )
            except Exception:
                LOG.exception(
                    "analytics_persistence_failed",
                    extra={
                        "correlation_id": correlation_id if item else "system",
                        "event_name": "analytics_persistence_failed",
                        "code": code if item else "",
                    },
                )
            finally:
                self._analytics.task_done()

    def stats(self, code: str) -> dict[str, object] | None:
        record = self.get(code)
        if record is None:
            return None
        with self._connection() as connection:
            row = connection.execute(
                "SELECT click_count FROM short_urls WHERE code = ?", (code,)
            ).fetchone()
            recent = connection.execute(
                "SELECT clicked_at FROM click_events WHERE code = ? "
                "ORDER BY clicked_at DESC, id DESC LIMIT ?",
                (code, RECENT_CLICKS),
            ).fetchall()
        return {
            "code": record.code,
            "click_count": row["click_count"] if row else 0,
            "created_at": record.created_at,
            "expires_at": record.expires_at,
            "recent_clicks": [item["clicked_at"] for item in recent],
        }

    def wait_for_analytics(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while self._analytics.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.005)
        return self._analytics.unfinished_tasks == 0

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._analytics.join()
        self._analytics.put(None)
        self._analytics.join()
        self._worker.join(timeout=5.0)


class ShortenerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], service: ShortenerService) -> None:
        self.service = service
        super().__init__(address, ShortenerHandler)


class ShortenerHandler(BaseHTTPRequestHandler):
    server: ShortenerHTTPServer

    def parse_request(self) -> bool:
        parsed = super().parse_request()
        supplied = self.headers.get("X-Correlation-ID", "")
        self.correlation_id = (
            supplied
            if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", supplied)
            else uuid.uuid4().hex
        )
        return parsed

    def log_message(self, format: str, *args: object) -> None:
        LOG.info(
            "http_request",
            extra={
                "correlation_id": getattr(self, "correlation_id", "system"),
                "event_name": "http_request",
                "client": self.client_address[0],
            },
        )

    def _json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _limited(self) -> bool:
        if self.server.service.limiter.allow(self.client_address[0]):
            return False
        self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate limit exceeded"})
        return True

    def _read_json(self) -> dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError(400, "invalid Content-Length") from exc
        if length <= 0 or length > MAX_BODY_BYTES:
            raise RequestError(413 if length > MAX_BODY_BYTES else 400, "invalid request body size")
        if self.headers.get("Transfer-Encoding"):
            raise RequestError(400, "transfer encoding is not supported")
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RequestError(400, "request body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise RequestError(400, "request body must be a JSON object")
        return payload

    def do_GET(self) -> None:
        if self._limited():
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok"})
            return
        if path.startswith("/stats/"):
            code = path.removeprefix("/stats/")
            if not CODE_PATTERN.fullmatch(code):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid code"})
                return
            payload = self.server.service.stats(code)
            if payload is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "short URL not found"})
            else:
                self._json(HTTPStatus.OK, payload)
            return
        if path == "/" or "/" in path[1:] or not CODE_PATTERN.fullmatch(path[1:]):
            self._json(HTTPStatus.NOT_FOUND, {"error": "short URL not found"})
            return
        code = path[1:]
        record = self.server.service.get(code)
        if record is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "short URL not found"})
            return
        if record.is_expired():
            self._json(HTTPStatus.GONE, {"error": "short URL has expired"})
            return
        try:
            validate_target_url(record.target_url)
        except RequestError:
            LOG.warning(
                "stored_destination_rejected",
                extra={
                    "correlation_id": self.correlation_id,
                    "event_name": "stored_destination_rejected",
                    "code": code,
                },
            )
            self._json(HTTPStatus.GONE, {"error": "destination is no longer permitted"})
            return
        self.server.service.record_click_nonblocking(code, self.correlation_id)
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", record.target_url)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        if self._limited():
            return
        if urlsplit(self.path).path != "/shorten":
            self._json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
            return
        try:
            payload = self._read_json()
            target = payload.get("url")
            alias = payload.get("alias")
            ttl = payload.get("ttl_seconds")
            if alias is not None and not isinstance(alias, str):
                raise RequestError(400, "alias must be a string")
            if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int)):
                raise RequestError(400, "ttl_seconds must be an integer")
            record = self.server.service.create(target, alias, ttl)
        except RequestError as exc:
            self._json(exc.status, {"error": str(exc)})
            return
        except sqlite3.Error:
            LOG.exception(
                "database_write_failed",
                extra={
                    "correlation_id": self.correlation_id,
                    "event_name": "database_write_failed",
                },
            )
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "storage unavailable"})
            return
        self._json(
            HTTPStatus.CREATED,
            {
                "code": record.code,
                "created_at": record.created_at,
                "expires_at": record.expires_at,
            },
        )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    database: str | Path = "shortener.sqlite3",
    *,
    rate: float = 10.0,
    burst: float = 60.0,
) -> tuple[ShortenerHTTPServer, ShortenerService]:
    service = ShortenerService(database, rate=rate, burst=burst)
    try:
        server = ShortenerHTTPServer((host, port), service)
    except Exception:
        service.close()
        raise
    return server, service


def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JSONLogFormatter())
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        handlers=[handler],
        force=True,
    )
    host = os.environ.get("SHORTENER_HOST", "127.0.0.1")
    port = int(os.environ.get("SHORTENER_PORT", "8000"))
    database = os.environ.get("SHORTENER_DATABASE", "shortener.sqlite3")
    rate = float(os.environ.get("RATE_LIMIT_PER_SECOND", "10"))
    burst = float(os.environ.get("RATE_LIMIT_BURST", "60"))
    server, service = create_server(host, port, database, rate=rate, burst=burst)
    LOG.info(
        "shortener_started",
        extra={
            "correlation_id": uuid.uuid4().hex,
            "event_name": "shortener_started",
        },
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        service.close()


if __name__ == "__main__":
    main()
