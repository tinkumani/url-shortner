# Greenfield URL Shortener — Architecture Proposal

## Status

**Pending human approval.** This is the architecture-stage artifact for
Scenario 1. No files will be applied to `./target_service` until the human
operator approves this document at the orchestrator's architecture gate.

## Requirements and decisions

- Provide a standard-library Python 3.11+ HTTP service with `POST /shorten`,
  `GET /{code}`, `GET /stats/{code}`, and `GET /health`.
- Accept optional aliases and expiration TTLs. Validate alias syntax and
  collisions, bound request sizes and TTL values, and persist mappings in
  SQLite.
- Accept only HTTP(S) destination URLs. Reject credentials, malformed
  authorities, private/reserved/loopback/link-local IPs, local hostnames, and
  DNS answers that are not all globally routable. Resolve and validate at
  creation and again before redirecting, including cache hits, to reduce DNS
  rebinding risk. The service does not fetch destination URLs.
- Redirect with `302 Found` only. Resolve mappings from a bounded in-memory
  cache first and SQLite on cache misses. Return `410 Gone` after a mapping's
  TTL expires.
- Enqueue click timestamps onto a bounded in-memory queue and persist them on
  a daemon worker, never waiting on analytics writes in the redirect handler.
  If the queue is full, serve the redirect and record a dropped-event counter.
- Provide token-bucket request limiting, bounded per-client limiter state, and
  stable JSON error responses. Do not trust forwarded client-IP headers.
- Expose stats with click count, creation and expiration timestamps, and the
  latest ten click timestamps.

## Components and data model

The proposed implementation consists of `./target_service/app.py`, which
contains the HTTP server, service, URL policy, cache, database access,
analytics worker, and token bucket. SQLite stores `short_urls(code,
target_url, created_at, expires_at, click_count)` and
`click_events(id, code, clicked_at)`, with an index on `(code, clicked_at)`.
WAL mode and short-lived per-operation connections allow concurrent request
threads without sharing SQLite connections across threads.

`./target_service/tests/test_shortener.py` uses only `unittest` and local HTTP
servers. URL resolution is mocked for deterministic offline tests. Tests cover
route behavior, TTL, alias conflicts, redirect status, cache/database lookup,
stats, background click recording, rate limiting, health, request validation,
and URL policy rejection. `./target_service/README.md` documents startup,
configuration, routes, persistence, limits, and test invocation.

## Execution and safety

The HTTP server uses `ThreadingHTTPServer`. Rate limiting applies before route
work and uses a monotonic-clock token bucket with bounded client entries.
Payload sizes, TTL, alias length, cache entries, recent-click query size, and
analytics queue capacity are bounded. The analytics worker owns independent
database connections, catches and logs write failures without affecting
redirect responses, and has an explicit drain/close method for tests and
shutdown.

Redirect targets are validated when created and before every redirect. The
destination is not fetched by the service; validation prevents unsafe
destinations from being stored or emitted in `Location`. All generated
implementation paths are relative to the service root and will be checked by
the orchestrator before writing.

## Dependency-ordered implementation plan

1. Add `app.py` with the persistence model, policy checks, cache, rate limiter,
   analytics worker, HTTP handlers, and configurable entry point.
2. Add `tests/test_shortener.py` for offline unit and integration coverage.
3. Add `README.md` with operational and API documentation.
4. Run `python3 -m unittest discover -s target_service/tests -v`; inspect
   generated files and run a local health/shorten/redirect/stats smoke test.

## Approval boundary

The orchestrator will save this proposal under
`./scenarios/01_greenfield/artifacts/architecture.md` and pause for explicit
approval. Until approval, `./target_service` remains unchanged. On approval,
the implementation stage applies only the three files listed above. Rejection
or a policy failure triggers the orchestrator's safe-stop and target rollback.
