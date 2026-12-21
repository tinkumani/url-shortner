"""Greenfield URL shortener with guarded redirects and asynchronous analytics. Requirements: REQ-01 through REQ-06."""

from __future__ import annotations

import ipaddress
import hashlib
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
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import parse_qs, unquote, urlsplit


LOG = logging.getLogger("url_shortener")
CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
MAX_BODY_BYTES = 16_384
MAX_BATCH_BODY_BYTES = 1_000_000
MAX_BATCH_ITEMS = 50
MAX_URL_LENGTH = 2_048
MAX_TTL_SECONDS = 365 * 24 * 60 * 60
ANALYTICS_QUEUE_SIZE = 1_000
ANALYTICS_BATCH_SIZE = 10
ANALYTICS_FLUSH_INTERVAL = 1.0
CACHE_SIZE = 10_000
RECENT_CLICKS = 10


class JSONLogFormatter(logging.Formatter):
    """Render structured service logs with a request correlation identifier."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": timestamp(utc_now()),
            "correlation_id": getattr(record, "correlation_id", "system"),
            "request_id": getattr(record, "request_id", "system"),
            "actor": getattr(record, "actor", "system"),
            "event": getattr(record, "event_name", record.getMessage()),
            "level": record.levelname.lower(),
        }
        for field in ("client", "code", "error_type", "dropped_events", "batch_size", "request_id", "actor"):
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


@dataclass
class FlushRequest:
    completed: threading.Event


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
        api_keys: dict[str, str] | None = None,
        require_api_key: bool = False,
        blocked_domains: set[str] | None = None,
        max_ttl_seconds: int = 2_592_000,
        default_ttl_seconds: int | None = None,
    ) -> None:
        if not isinstance(require_api_key, bool):
            raise ValueError("require_api_key must be boolean")
        if not isinstance(max_ttl_seconds, int) or isinstance(max_ttl_seconds, bool) or not 1 <= max_ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError("invalid maximum TTL")
        if default_ttl_seconds is not None and (
            not isinstance(default_ttl_seconds, int) or isinstance(default_ttl_seconds, bool)
            or not 1 <= default_ttl_seconds <= max_ttl_seconds
        ):
            raise ValueError("invalid default TTL")
        if api_keys is not None and not isinstance(api_keys, dict):
            raise ValueError("api_keys must be a mapping")
        if any(not isinstance(key, str) or not key or not isinstance(tier, str) or tier not in {"standard", "enterprise"} for key, tier in (api_keys or {}).items()):
            raise ValueError("invalid API key configuration")
        if require_api_key and not api_keys:
            raise ValueError("API keys are required but none are configured")
        self.api_keys = dict(api_keys or {})
        self.require_api_key = require_api_key
        self.max_ttl_seconds = max_ttl_seconds
        self.default_ttl_seconds = default_ttl_seconds
        self.blocked_domains = set()
        for domain in blocked_domains or set():
            if not isinstance(domain, str) or not domain.rstrip(".") or any(c in domain for c in "/:@ \t\r\n"):
                raise ValueError("invalid blocked domain")
            try:
                self.blocked_domains.add(domain.rstrip(".").encode("idna").decode("ascii").lower())
            except UnicodeError as exc:
                raise ValueError("invalid blocked domain") from exc
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.cache_size = cache_size
        self._cache: dict[str, ShortURL] = {}
        self._cache_lock = threading.Lock()
        self._analytics: queue.Queue[tuple[str, str, str] | FlushRequest | None] = queue.Queue(
            maxsize=analytics_queue_size
        )
        self._closed = False
        self.dropped_events = 0
        self.failed_flushes = 0
        self.buffered_pending = 0
        self._analytics_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self.limiter = TokenBucket(rate, burst, max_clients)
        self.tier_limiters = {
            "standard": TokenBucket(rate, burst, max_clients),
            "enterprise": TokenBucket(rate * 5, burst * 5, max_clients),
        }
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

    def validate_destination(self, target_url: str) -> str:
        safe_url = validate_target_url(target_url)
        host = urlsplit(safe_url).hostname
        if host is not None:
            try:
                host = host.rstrip(".").encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise RequestError(400, "url hostname is malformed") from exc
            if any(host == domain or host.endswith("." + domain) for domain in self.blocked_domains):
                raise RequestError(400, "blocked_domain")
        return safe_url

    def _prepare_record(self, target_url: str, alias: str | None, ttl_seconds: int | None) -> ShortURL:
        safe_url = self.validate_destination(target_url)
        if alias is not None and (
            not isinstance(alias, str) or not CODE_PATTERN.fullmatch(alias)
        ):
            raise RequestError(400, "alias must be 3-32 letters, digits, '_' or '-'")
        if ttl_seconds is None:
            ttl_seconds = self.default_ttl_seconds
        if ttl_seconds is not None:
            if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
                raise RequestError(400, "ttl_seconds must be an integer")
            if not 1 <= ttl_seconds <= self.max_ttl_seconds:
                raise RequestError(400, "ttl_exceeded")
        code = alias or secrets.token_urlsafe(6).replace("-", "_")[:10]
        created = utc_now()
        expires = timestamp(created + timedelta(seconds=ttl_seconds)) if ttl_seconds else None
        return ShortURL(code, safe_url, timestamp(created), expires, 0)

    @staticmethod
    def _insert_record(connection: sqlite3.Connection, record: ShortURL) -> None:
        connection.execute(
            """INSERT INTO short_urls
               (code, target_url, created_at, expires_at, click_count)
               VALUES (?, ?, ?, ?, 0)""",
            (record.code, record.target_url, record.created_at, record.expires_at),
        )

    def create(self, target_url: str, alias: str | None, ttl_seconds: int | None) -> ShortURL:
        record = self._prepare_record(target_url, alias, ttl_seconds)
        try:
            with self._connection() as connection:
                self._insert_record(connection, record)
        except sqlite3.IntegrityError as exc:
            raise RequestError(409, "alias already exists") from exc
        self._cache_put(record)
        return record

    def create_batch(self, items: object) -> dict[str, object]:
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH_ITEMS:
            raise RequestError(400, "items must be an array containing 1-50 entries")
        results: list[dict[str, object]] = [{} for _ in items]
        prepared: list[tuple[int, ShortURL]] = []
        created: list[ShortURL] = []
        for index, item in enumerate(items):
            target = item.get("url") if isinstance(item, dict) else None
            try:
                if not isinstance(item, dict):
                    raise RequestError(400, "item must be an object")
                record = self._prepare_record(
                    target, item.get("custom_alias"), item.get("ttl_seconds")
                )
                prepared.append((index, record))
            except RequestError as exc:
                results[index] = {
                    "index": index, "ok": False, "target_url": target, "error": str(exc)
                }
        with self._connection() as connection:
            for index, record in prepared:
                try:
                    self._insert_record(connection, record)
                except sqlite3.IntegrityError:
                    results[index] = {
                        "index": index,
                        "ok": False,
                        "target_url": record.target_url,
                        "error": "alias already exists",
                    }
                    continue
                created.append(record)
                results[index] = {
                    "index": index,
                    "ok": True,
                    "code": record.code,
                    "target_url": record.target_url,
                    "created_at": record.created_at,
                    "expires_at": record.expires_at,
                }
        for record in created:
            self._cache_put(record)
        return {"results": results, "succeeded": len(created), "failed": len(items) - len(created)}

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
        dropped = None
        with self._analytics_lock:
            if self._closed:
                return
            try:
                self._analytics.put_nowait((code, timestamp(utc_now()), correlation_id))
                self.buffered_pending += 1
            except queue.Full:
                self.dropped_events += 1
                dropped = self.dropped_events
        if dropped is not None:
            LOG.warning(
                "analytics_buffer_overflow",
                extra={
                    "correlation_id": correlation_id,
                    "event_name": "analytics_buffer_overflow",
                    "dropped_events": dropped,
                },
            )

    def _flush_batch(self, batch: list[tuple[str, str, str]]) -> None:
        if not batch:
            return
        try:
            counts = Counter(code for code, _, _ in batch)
            with self._connection() as connection:
                connection.executemany(
                    "INSERT INTO click_events(code, clicked_at) VALUES (?, ?)",
                    [(code, clicked_at) for code, clicked_at, _ in batch],
                )
                connection.executemany(
                    "UPDATE short_urls SET click_count = click_count + ? WHERE code = ?",
                    [(count, code) for code, count in counts.items()],
                )
            with self._cache_lock:
                for code, count in counts.items():
                    cached = self._cache.get(code)
                    if cached is not None:
                        self._cache[code] = ShortURL(
                            cached.code, cached.target_url, cached.created_at,
                            cached.expires_at, cached.click_count + count,
                        )
        except sqlite3.Error:
            with self._analytics_lock:
                self.failed_flushes += 1
            LOG.exception(
                "analytics_flush_failed",
                extra={
                    "correlation_id": batch[0][2],
                    "event_name": "analytics_flush_failed",
                    "batch_size": len(batch),
                },
            )
        finally:
            with self._analytics_lock:
                self.buffered_pending -= len(batch)
            for _ in batch:
                self._analytics.task_done()

    def _analytics_worker(self) -> None:
        batch: list[tuple[str, str, str]] = []
        deadline = 0.0
        while True:
            try:
                timeout = max(0.0, deadline - time.monotonic()) if batch else None
                item = self._analytics.get(timeout=timeout)
            except queue.Empty:
                self._flush_batch(batch)
                batch = []
                continue
            if item is None:
                self._flush_batch(batch)
                self._analytics.task_done()
                return
            if isinstance(item, FlushRequest):
                self._flush_batch(batch)
                batch = []
                self._analytics.task_done()
                item.completed.set()
                continue
            if not batch:
                deadline = time.monotonic() + ANALYTICS_FLUSH_INTERVAL
            batch.append(item)
            if len(batch) >= ANALYTICS_BATCH_SIZE:
                self._flush_batch(batch)
                batch = []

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
        return self.flush(timeout)

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._lifecycle_lock:
            with self._analytics_lock:
                if self._closed:
                    return self.buffered_pending == 0
                failures = self.failed_flushes
            request = FlushRequest(threading.Event())
            try:
                self._analytics.put(request, timeout=max(0.0, deadline - time.monotonic()))
            except queue.Full:
                return False
            if not request.completed.wait(max(0.0, deadline - time.monotonic())):
                return False
            with self._analytics_lock:
                return self.failed_flushes == failures

    def close(self) -> None:
        with self._lifecycle_lock:
            with self._analytics_lock:
                if self._closed:
                    return
                self._closed = True
            self._analytics.put(None)
            self._worker.join(timeout=10.0)
            if self._worker.is_alive():
                raise TimeoutError("analytics worker did not stop")


class ShortenerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], service: ShortenerService) -> None:
        self.service = service
        super().__init__(address, ShortenerHandler)


class ShortenerHandler(BaseHTTPRequestHandler):
    server: ShortenerHTTPServer

    def parse_request(self) -> bool:
        self.request_id = str(uuid.uuid4())
        self.actor = "anonymous"
        parsed = super().parse_request()
        if not parsed:
            return False
        supplied_request_id = self.headers.get("X-Request-ID", "")
        if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", supplied_request_id):
            self.request_id = supplied_request_id
        supplied = self.headers.get("X-Correlation-ID", "")
        self.correlation_id = (
            supplied
            if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", supplied)
            else uuid.uuid4().hex
        )
        return parsed

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        self.send_header("X-Request-ID", getattr(self, "request_id", str(uuid.uuid4())))

    def log_message(self, format: str, *args: object) -> None:
        LOG.info(
            "http_request",
            extra={
                "correlation_id": getattr(self, "correlation_id", "system"),
                "event_name": "http_request",
                "client": self.client_address[0],
                "request_id": getattr(self, "request_id", "system"),
                "actor": getattr(self, "actor", "anonymous"),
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

    def _limited(self, *, protected: bool = False) -> bool:
        service = self.server.service
        supplied = self.headers.get_all("X-API-Key", [])
        tier = None
        if len(supplied) == 1:
            for key, configured_tier in service.api_keys.items():
                if secrets.compare_digest(supplied[0].encode("utf-8"), key.encode("utf-8")):
                    tier = configured_tier
        if protected and ((supplied and tier is None) or (service.require_api_key and tier is None)):
            if not service.limiter.allow(self.client_address[0]):
                self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate limit exceeded"})
                return True
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "invalid_api_key"})
            return True
        if tier is not None:
            identity = hashlib.sha256(supplied[0].encode("utf-8")).hexdigest()
            self.actor = "api_key:" + tier + ":" + identity[:12]
            limiter = service.tier_limiters[tier]
        else:
            identity = self.client_address[0]
            limiter = service.limiter
        if limiter.allow(identity):
            return False
        self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate limit exceeded"})
        return True

    def _read_json(self, max_body_bytes: int = MAX_BODY_BYTES) -> dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError(400, "invalid Content-Length") from exc
        if length <= 0 or length > max_body_bytes:
            raise RequestError(413 if length > max_body_bytes else 400, "invalid request body size")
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
        path = unquote(urlsplit(self.path).path)
        if self._limited(protected=path.startswith("/stats/")):
            return
        if path == "/health":
            payload: dict[str, object] = {"status": "ok"}
            if parse_qs(urlsplit(self.path).query).get("analytics") == ["1"]:
                with self.server.service._analytics_lock:
                    payload.update(
                        buffered_pending=self.server.service.buffered_pending,
                        dropped_events=self.server.service.dropped_events,
                        failed_flushes=self.server.service.failed_flushes,
                    )
            self._json(HTTPStatus.OK, payload)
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
            self.server.service.validate_destination(record.target_url)
        except RequestError:
            LOG.warning(
                "stored_destination_rejected",
                extra={
                    "correlation_id": self.correlation_id,
                    "event_name": "stored_destination_rejected",
                    "code": code,
                    "request_id": self.request_id,
                    "actor": self.actor,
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
        path = urlsplit(self.path).path
        if self._limited(protected=path in {"/shorten", "/shorten/batch"}):
            return
        if path not in {"/shorten", "/shorten/batch"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "route not found"})
            return
        try:
            if path == "/shorten/batch":
                payload = self._read_json(MAX_BATCH_BODY_BYTES)
                result = self.server.service.create_batch(payload.get("items"))
                self._json(HTTPStatus.OK, result)
                return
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
                    "request_id": self.request_id,
                    "actor": self.actor,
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
    api_keys: dict[str, str] | None = None,
    require_api_key: bool = False,
    blocked_domains: set[str] | None = None,
    max_ttl_seconds: int = 2_592_000,
    default_ttl_seconds: int | None = None,
) -> tuple[ShortenerHTTPServer, ShortenerService]:
    service = ShortenerService(
        database, rate=rate, burst=burst, api_keys=api_keys,
        require_api_key=require_api_key, blocked_domains=blocked_domains,
        max_ttl_seconds=max_ttl_seconds, default_ttl_seconds=default_ttl_seconds,
    )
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
    keys = json.loads(os.environ.get("SHORTENER_API_KEYS", "{}"))
    require_key_value = os.environ.get("REQUIRE_API_KEY", "false").lower()
    if require_key_value not in {"true", "false"}:
        raise ValueError("REQUIRE_API_KEY must be true or false")
    blocked = {domain.strip() for domain in os.environ.get("BLOCKED_DOMAINS", "").split(",") if domain.strip()}
    maximum = int(os.environ.get("MAX_TTL_SECONDS", "2592000"))
    default_ttl_value = os.environ.get("DEFAULT_TTL_SECONDS")
    default_ttl = int(default_ttl_value) if default_ttl_value is not None else None
    server, service = create_server(
        host, port, database, rate=rate, burst=burst, api_keys=keys,
        require_api_key=require_key_value == "true", blocked_domains=blocked,
        max_ttl_seconds=maximum, default_ttl_seconds=default_ttl,
    )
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
