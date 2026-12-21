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
  `ttl_seconds` (1 second through 365 days). It returns `201` with the code and
  creation/expiration timestamps. Duplicate aliases return `409`.
- `GET /{code}` redirects with `302 Found`. Missing codes return `404`;
  expired codes return `410`. Redirect destinations must use HTTP or HTTPS,
  must not contain credentials, and must resolve exclusively to globally
  routable addresses. Destinations are checked when stored and before every
  redirect. The service does not fetch the destination.
- `GET /stats/{code}` returns click count, creation/expiration timestamps, and
  up to ten most recent click timestamps.
- `GET /health` returns a JSON health status.

Requests are rate-limited by the connecting peer address; forwarded-IP headers
are intentionally ignored. JSON request bodies are size-limited. Redirects use
`Cache-Control: no-store`; click events are queued and written asynchronously.
If the bounded analytics queue fills, the redirect still succeeds and the
dropped-event counter is incremented.

## Tests

Run unit and local HTTP integration tests with:

```sh
python3 -m unittest discover -s tests -v
```

The test suite does not require external network access; DNS is mocked for URL
policy tests and the local HTTP server is used for route integration tests.
