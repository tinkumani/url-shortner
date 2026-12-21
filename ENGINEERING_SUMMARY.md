# Final engineering summary

## Plan and rationale

The orchestrator wraps probabilistic agent output in a deterministic DAG,
explicit dependencies, policy checks, human checkpoints, retry ceilings,
snapshot recovery, and structured evidence. This reduces uncontrolled agent
side effects without claiming that generated code is correct. The target is a
separate standard-library URL shortener with SQLite, a cache and background
analytics. The supplied assignment sections were not present in the
repository, so this review addresses the deliverables described in the
request rather than asserting compliance with unseen text.

## Scenario walkthrough

1. **Greenfield:** [`01_greenfield_approved/`](./scenarios/01_greenfield_approved/)
   records requirements, architecture approval, parallel implementation,
   testing and documentation artifacts, the barrier, and release approval.
   The saved audit reports success and zero retries or rollbacks; its testing
   artifact explicitly says tests had not yet been run. The separate
   [`01_greenfield/`](./scenarios/01_greenfield/) trace records EOF at the
   approval prompt and successful rollback.
2. **Brownfield:** [`02_brownfield/`](./scenarios/02_brownfield/) records
   architecture and release approvals for batch creation and buffered
   analytics. Its audit contains four successful runs; its metrics file
   describes the latest run. The testing artifact describes, rather than
   executes, tests and records limited local mocked-DNS performance samples.
3. **Ambiguous/replanning:** [`03_ambiguous_replan/`](./scenarios/03_ambiguous_replan/)
   records approvals at requirements, architecture and release for optional
   API keys, tiers, blocklists, TTL limits and request IDs. **Its saved audit
   has no hash-drift or invalidation events.** The current orchestrator test
   `test_ambiguous_fixture_marker_and_upstream_drift` separately exercises
   an upstream edit at release and verifies downstream re-execution. Follow
   the [README replay steps](./README.md#replay-the-three-scenarios) to
   produce a new trace.

Current validation: 12 orchestrator and 27 service tests passed with Python
3.13.2 in this review. The suite uses local HTTP and mocked destination DNS;
it is not evidence that a live provider or production deployment was tested.
Replay approval and a successful testing node alone are not test results.

## Key engineering trade-offs

- **Fixed DAG vs. open-ended loops:** deterministic ordering and a parallel
  barrier improve auditability, at the cost of a fixed workflow and limited
  adaptation. Retry feedback is bounded, not an open-ended agent loop.
- **Directory snapshots vs. git-only rollback:** snapshots restore even
  uncommitted target contents, but copying/replacing a live directory or
  SQLite/WAL is unsafe without quiescence. Git remains useful for review and
  durable history; neither replaces database backups.
- **Standard library vs. frameworks:** no third-party runtime dependencies
  simplifies setup, but this prototype owns its HTTP server, concurrency,
  configuration and operational hardening.
- **302 vs. 301:** temporary redirects and `no-store` avoid permanent browser
  caching that could bypass later analytics.
- **Bounded analytics vs. synchronous writes:** redirect requests enqueue
  without SQLite writes; overflow, failed flushes and crashes can lose events.
  Stats read committed data and are eventually consistent.
- **Batch `200`:** a valid envelope returns ordered per-item results even for
  partial failures; transaction-level errors do not claim success.
- **Optional API keys:** default unauthenticated mode preserves compatibility;
  when enabled, protected routes reject missing/invalid keys, while redirects
  and health remain public. Tiered per-key limits are process-local.
- **Opt-in health metrics:** `/health?analytics=1` adds buffer counters while
  the original `/health` JSON remains unchanged.

## Validation, risks and guardrails

The service checks URL schemes, credentials, DNS and globally routable
addresses at creation and again at redirect; the optional domain blocklist
matches domains and subdomains. The orchestrator checks relative paths and
symlink escapes and rejects unsafe artifact URLs. These controls have limits:
DNS checks are not pinned to a subsequent network connection, and generated
content is not sandboxed. The service redirects rather than fetching target
content; the live API adapter validates a hostname before its HTTP client
connects, so DNS rebinding/redirect behavior still warrants independent review.

The engine limits retries and snapshots for rollback, but **does not prevent
test tampering**: generated implementation files may replace existing tests,
and the testing stage does not execute them. Preserve an independent baseline,
review diffs and approvals, and run tests outside the agent's write scope
before release. Fixture baseline hashes are informative, not enforced. The
orchestrator also does not enforce a human-approved file allowlist.

## Assumptions and prototype limitations

- Replay validates control-plane scheduling and drift mechanics using static
  fixtures; it cannot semantically adapt implementation to upstream edits.
  Live mode passes direct upstream artifacts to a provider, but adaptive
  generation and correctness are not guaranteed; it does not automatically
  ingest the target source or execute tests.
- This is a single-node SQLite/in-memory-cache and in-memory-queue prototype.
  Distributed deployment would need shared durable storage, rate limits and
  analytics infrastructure, such as appropriately designed PostgreSQL and
  Redis services, plus observability, TLS and operational controls.
- The default enterprise TTL cap changes the previous explicit one-year
  limit to 30 days; omitted TTLs remain non-expiring unless configured.
  Test environments and mocked DNS do not establish production latency SLAs.
- No production deployment, external provider run, independent security audit,
  or sustained load test was performed as part of this documentation review.
