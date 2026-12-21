# Brownfield Impact Analysis

## Status and scope

Approval is required before preparing the brownfield replay implementation.
During setup, do not modify `../target_service`; the orchestrator may apply
the fixture only after the operator approves its architecture gate.

## Requirements

- **B-01:** Add `POST /shorten/batch` with an `items` array of one to 50
  objects, each containing `url` and optional `custom_alias` and `ttl_seconds`.
  Return ordered per-item results with index, `ok`, `target_url` and either
  `code`, `created_at`, `expires_at` or `error`, plus aggregate `succeeded`
  and `failed` counts. Do not construct `short_url`. A valid envelope returns
  HTTP 200 even when some or all items fail; an invalid envelope returns
  HTTP 400 or 422.
- **B-02:** Process items independently within a single database transaction:
  valid items persist despite individual validation or alias-conflict errors.
  An unexpected transaction-level failure must not report rolled-back items
  as successes.
- **B-03:** Preserve the existing `POST /shorten`, `GET /{code}`, and
  `GET /stats/{code}` contracts, 302 redirects, HTTP and HTTPS support, and
  URL checks at creation and again at redirect.
- **B-04:** Use a bounded 1,000-event queue with non-blocking enqueue and
  background batch persistence at 10 events or a one-second interval. Flush
  on orderly shutdown and expose an explicit flush for tests and callers.
  Stats continue to read committed counts without a forced flush. Log and
  count overflow and failed flushes; never retry indefinitely.
- **B-05:** Expose buffered pending events, dropped events, and failed flushes
  through `/health?analytics=1`, while keeping the existing `/health`
  response unchanged and not weakening existing tests.
- **B-06:** Measure local redirect cache-hit p95 below 5 ms and p99 below
  15 ms, cache-miss p95 below 25 ms and p99 below 50 ms, analytics enqueue
  overhead below 0.5 ms, and full 50-item batch p95 below 100 ms under 20
  concurrent requests. Report the workload, DNS conditions, sample sizes,
  baseline, and any failures; do not claim guarantees from an unrepresentative
  or unexecuted benchmark.

## Existing behavior and impacts

- `../target_service/app.py`: `ShortenerHandler.do_POST` currently accepts
  only `/shorten`; add the batch route without changing the existing one.
  `ShortenerService.create` validates URL, alias and TTL, then inserts and
  commits one record. Extract shared validation and insertion behavior so
  batch items use one connection and transaction while preserving single-item
  validation and duplicate-alias behavior. Preserve input order and use
  per-item errors for invalid URLs, invalid aliases or TTLs, and collisions.
  The current 16,384-byte request cap cannot hold 50 maximum-length URLs;
  provide a bounded batch-specific body limit without changing the existing
  endpoint's limit.
- `../target_service/app.py`: `record_click_nonblocking` already uses
  `put_nowait`; `_analytics_worker` currently commits one event per
  transaction. Replace only the worker's persistence mechanics with bounded
  batches, transactional event inserts and count updates. Keep redirect
  request threads free of analytics database writes. Account for queued and
  in-flight events when flushing and shutting down. Log
  `analytics_buffer_overflow` and `analytics_flush_failed`; expose counters
  and ensure a failed transaction is not reported as persisted.
- `../target_service/app.py`: `stats` continues to read committed SQLite
  counts without waiting for analytics and remains eventually consistent.
  Overflow and failed batches are dropped and cannot appear in the count.
  Expose internal queue and loss counters on opt-in `/health?analytics=1`;
  the unqualified `/health` retains its existing exact JSON response.
- `../target_service/tests/test_shortener.py`: retain all current tests.
  Add focused unit and local HTTP integration coverage for batch limits,
  ordering, partial failures, aliases and TTL, URL safety, transaction errors,
  batched flush, shutdown, overflow, failure reporting, and existing routes.
  Test meaningful latency and throughput criteria separately from functional
  assertions and disclose any environmental limitations.
- `../target_service/README.md`: document the batch contract, eventual
  buffering and flush behavior, loss policy, observability, and benchmark
  method. Retain the existing API documentation.
- `replay_artifacts_brownfield.json`: provide all six replay nodes. The
  implementation node contains a `files` map with complete replacement
  contents for the three target files above, because the current engine only
  applies implementation-node files. Testing and documentation nodes describe
  the generated tests and documentation; they do not themselves apply files
  or run tests.
- `main.py`: add `--fixture` as an alias for the existing
  `--replay-artifacts` option, preserving its default and existing option.
- `tests/test_orchestrator.py`: test the new option and, using a temporary
  copy of the service, validate that the fixture can pass the actual replay
  gates and preserve the original target. Test execution and benchmark
  evidence must be reported separately: the current replay testing node emits
  recorded text rather than executing its contents.

## Data flow and failure behavior

Batch requests are rate limited once, parsed with a bounded body limit,
validated item by item, and written using a single SQLite transaction. Valid
items are committed before success results are returned. Redirects continue
to revalidate destination DNS and return 302 independently of analytics.
Accepted analytics events enter an in-memory queue, then a background worker
flushes batches to SQLite; orderly close drains accepted work. Queue overflow,
flush errors, and abrupt process termination may lose analytics events.
The existing cache, SQLite tables and stored records must remain compatible;
no destructive schema migration is planned.

The replay fixture is static: editing its architecture during the interactive
gate does not regenerate or adapt the recorded implementation. The
orchestrator snapshots the target before execution and restores it on a
terminal failure or human refusal. A later operational rollback restores the
previous application files while retaining the existing compatible SQLite
schema; back up the database before rollout. In-flight analytics may be lost.
The engine snapshots and may restore the entire target directory, not just
generated files. Stop the service and keep the live SQLite database and its
WAL outside the target directory before a replay; otherwise a rollback can
replace live or inconsistent database files. The fixture replaces whole files
and does not verify their starting hashes, so compare the recorded baseline
hashes with the target before approval to avoid overwriting later edits.

## Approved task decomposition requested

Setup writes only `IMPACT_ANALYSIS.md`, `replay_artifacts_brownfield.json`,
`main.py`, and `tests/test_orchestrator.py` under `orchestrator`. It does not
modify `../target_service`. The fixture's implementation is limited to
`app.py`, `tests/test_shortener.py`, and `README.md` relative to the target.
Exercise it only against a temporary copy during setup. The human operator's
later interactive approval controls applying it to the real target.

## Recorded target baseline SHA-256

- `app.py`: `9827cee86c595be2c1275de2f35e3cb4390d67fffa0932eb4c1cbaef6e02c480`
- `tests/test_shortener.py`: `dc7141e6c8c500dfb2dc522c52522f6793c84e313da5f8768c30e2ebcb468b92`
- `README.md`: `f39f9c8396c239aca286a8e12f4a29ba6cee15004e1060cb3421977221b8d3ea`
