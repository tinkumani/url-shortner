# URL Shortener

A dependency-free Python 3.11+ URL shortener with SQLite persistence, guarded
HTTP(S) redirects, expiring links, per-client token-bucket limits, and
asynchronous click analytics.

## Run

Start from this directory:

```sh
python3 app.py
```

By default the service listens on `127.0.0.1:8000` and stores data in
`shortener.sqlite3`. Configure it with `SHORTENER_HOST`, `SHORTENER_PORT`,
`SHORTENER_DATABASE`, `RATE_LIMIT_PER_SECOND`, `RATE_LIMIT_BURST`, and
`LOG_LEVEL`. Set the host to `0.0.0.0` only behind an appropriately configured
production network boundary and TLS-terminating reverse proxy.

## API

- `POST /shorten` accepts a JSON object with required `url`, optional `alias`
  (3–32 letters, digits, underscore, or hyphen), and optional integer
  `ttl_seconds` (1 second through the configured maximum, 30 days by default).
  It returns `201` with the code and
  creation/expiration timestamps. Duplicate aliases return `409`.
- `POST /shorten/batch` accepts `{"items":[{"url":"...","custom_alias":"...",
  "ttl_seconds":3600}]}` with 1–50 objects. Alias and TTL are optional. A
  valid request returns `200` with ordered `results`, `succeeded`, and `failed`.
  Each result has `index`, `ok`, and `target_url`; successes also have `code`,
  `created_at`, and `expires_at`, while failures have `error`. Invalid entries
  do not prevent valid siblings from being saved. Invalid envelopes return
  `400`; storage failures return `500` and roll back the transaction.
- `GET /{code}` redirects with `302 Found`. Missing codes return `404`;
  expired codes return `410`. Redirect destinations must use HTTP or HTTPS,
  must not contain credentials, and must resolve exclusively to globally
  routable addresses. Destinations are checked when stored and before every
  redirect. The service does not fetch the destination.
- `GET /stats/{code}` returns click count, creation/expiration timestamps, and
  up to ten most recent click timestamps.
- `GET /health` returns a JSON health status.
- `GET /health?analytics=1` additionally reports `buffered_pending`,
  `dropped_events`, and `failed_flushes`.

Requests are rate-limited by the connecting peer address; forwarded-IP headers
are intentionally ignored. JSON request bodies are size-limited. Redirects use
`Cache-Control: no-store`; click events are queued and written asynchronously.
The bounded queue holds 1,000 pending entries. A background worker persists
batches of up to ten events or flushes after one second; it flushes on orderly
shutdown. Overflow drops new events and increments `dropped_events`. A failed
SQLite flush drops that batch, logs the failure, and increments `failed_flushes`.
Abrupt process termination can lose pending events. Statistics read committed
data without forcing a flush, so they are eventually consistent; tests or
service owners can call `service.flush()` to wait for queued work.

Batch inputs use the same HTTP(S), public DNS, alias and TTL checks as single
creation. DNS is checked again on redirects. Batch inserts share one SQLite
transaction, while per-item validation and alias errors remain independent.
Existing database tables are unchanged, so rollback can restore the old
application files without a schema migration.

## Enterprise controls

- `SHORTENER_API_KEYS` is a JSON object mapping secret keys to `standard` or
  `enterprise`. Supply it through the deployment's secret configuration,
  never source code or logs. `REQUIRE_API_KEY=true` protects creation and stats
  with `X-API-Key`; missing or invalid keys receive `401 invalid_api_key`.
  The default is false; a supplied invalid key is still rejected on protected
  routes. Redirects and health remain public. Authenticated keys have
  per-key buckets, with enterprise rate and capacity five times standard;
  unauthenticated requests retain the existing per-peer bucket.
- `BLOCKED_DOMAINS` is an optional comma-separated set. Exact hosts and their
  subdomains are checked case-insensitively at creation and redirect, in
  addition to existing scheme and public-address validation.
- `MAX_TTL_SECONDS` defaults to 2,592,000. Values over the maximum or at most
  zero are rejected with `ttl_exceeded`. Omitted TTLs remain non-expiring
  unless `DEFAULT_TTL_SECONDS` is configured. Existing stored links are not
  modified. This changes the earlier one-year explicit maximum.
- Valid `X-Request-ID` values (1–64 letters, digits, dot, underscore or
  hyphen) are echoed; otherwise a UUID is generated. Request logs include
  request ID and a tier plus truncated key fingerprint, never the key itself.
  Failed authentication is rate limited by peer address. Terminate TLS at a
  trusted proxy; API keys should be high-entropy secrets.

For local latency evaluation, compare the old and new service under the same
loopback HTTP workload, sampling cache-hit and forced-cache-miss redirects and
analytics enqueue time separately. Run full 50-item batches with 20 concurrent
clients, recording at least p95 and p99 and the sample count. Mock destination
DNS only for a controlled prototype measurement and report this explicitly;
real DNS, hardware, concurrent database activity, and network deployment can
change the results.

## Tests

Run unit and local HTTP integration tests with:

```sh
python3 -m unittest discover -s tests -v
```

The test suite does not require external network access; DNS is mocked for URL
policy tests and the local HTTP server is used for route integration tests.
