# Brownfield requirements

- B-01: Add POST /shorten/batch with 1 to 50 object items. Each object has
  url, optional custom_alias, and optional ttl_seconds. Return ordered results
  with index, ok, target_url, and either code/created_at/expires_at or error,
  plus succeeded and failed totals. Reject malformed or out-of-range envelopes.
- B-02: Commit valid siblings independently of validation and alias-conflict
  failures using one batch transaction; do not claim success on transaction failure.
- B-03: Preserve the existing single shortening, 302 redirect and stats
  contracts, including HTTP and HTTPS and public-address DNS checks at creation
  and redirect. Keep existing tests.
- B-04: Keep analytics off the redirect path using a bounded 1,000-event queue,
  batches of 10 or a one-second interval, orderly shutdown flush, explicit
  flush, and logged/counted overflow and persistence failure. Stats remain
  eventually consistent. The opt-in health query exposes queue/loss counters.
- B-06: Verify local redirect and batch latency targets against the baseline
  with the stated concurrent workload, and disclose measurement conditions.

Regression risks include alias conflict behavior, URL revalidation, expiry,
rate limiting, SQLite rollback and locking, queue overflow, lost in-flight
events, shutdown, stale caches, and replacement of newer target files.
