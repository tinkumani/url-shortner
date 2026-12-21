# Final engineering summary

## Java Maven implementation

The Java 17+ multi-module parent [`pom.xml`](./pom.xml) contains the
standard-library control plane in [`orchestrator/`](./orchestrator/) and the
Spring Boot 3.3.13, Spring Data JPA and H2 service in
[`target-service/`](./target-service/). Maven Wrapper 3.9.9 removes the need
for a globally installed Maven; first-time distribution and dependency
downloads require repository access.

The Java DAG runs requirements, architecture approval, implementation and
documentation in parallel where eligible, testing after implementation, and
release readiness after testing and documentation. Testing invokes the Maven
wrapper against the target before the release gate. The engine records
stage hashes and decisions, bounded retries, snapshots and rollback, and
downstream invalidation on detected upstream drift. Replay emits static
templates; live mode invokes a configured external executable and is not
guaranteed to adapt code correctly. The Java service uses an in-memory H2
database by default, Base62 codes, HTTPS destination checks, a 30-day TTL
ceiling, 302 redirects and a bounded background analytics queue. Per-process
token buckets limit creation and stats: enterprise keys get 150 capacity and
15 tokens/second; standard keys and anonymous IPs get 30 and 3. Redirects and
health remain unthrottled. The documentation stage generates an OpenAPI
contract matching each replay scenario.

### Recorded Java runs

| Run | Evidence in its audit and metrics |
| --- | --- |
| [`01_greenfield`](./runs/01_greenfield/) | Six stages succeeded; architecture and release were approved. |
| [`02_brownfield`](./runs/02_brownfield/) | Six stages succeeded; architecture and release were approved. |
| [`03_ambiguous_replan`](./runs/03_ambiguous_replan/) | Six stages succeeded; requirements, architecture and release were approved. The audit contains **no** hash-drift or invalidation events. |

Each saved Java run reports zero retries and rollbacks. Those historical runs
predate scenario-specific templates and do not establish distinct semantic
implementations. Current replay templates distinguish core, batch/analytics
and enterprise scenarios. The Java drift JUnit test
separately verifies re-execution after an upstream edit. Audit records report
stage outcomes, not the Maven test console output.

Local Surefire reports are build outputs, not archived run evidence. Reproduce
validation from the root with:

```sh
./mvnw -f orchestrator/pom.xml test
./mvnw -f target-service/pom.xml test
./mvnw test
```

See the [Java replay commands](./README.md#java-replay-scenarios) for all
three scenarios and an isolated target. Both control planes hash existing test
files and reject modifications or deletions; new tests cannot be disabled by
the recognized markers. These checks are not a sandbox or a complete
test-tampering defense. Destination validation
and DNS checks are not a substitute for an independent security review.

## Python implementation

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
   the [README replay steps](./README.md#replay-the-three-python-scenarios) to
   produce a new trace.

The Python suite uses local HTTP and mocked destination DNS;
it is not evidence that a live provider or production deployment was tested.
Historical replay approvals do not establish that tests were executed.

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

The engines limit retries, snapshot for rollback and enforce byte-for-byte
baselines for pre-existing test files. Python executes target `unittest` after
implementation; Java executes target Maven tests and checks fresh Surefire
reports. Both fail closed for failed, zero-test and all-skipped suites.
Disabled-test checks and hashes cannot prove semantic test integrity or
isolate untrusted code. Preserve independent baselines and review results.
The orchestrator does not enforce a human-approved file allowlist.

Fallback is disabled by default; when explicitly configured, it runs once
after primary exhaustion or generated-output policy failure and must pass the
same gates. Human rejection, integrity failures and mandatory-test failures
remain terminal. Audit events identify the supplied approver and optionally
record a note. New JSONL events are chained to the exact previous line, and
metrics include `fallback_count`; historical unchained logs are unchanged.
An unkeyed chain without an external checkpoint cannot authenticate an
approver or detect full replacement or truncation.

## Assumptions and prototype limitations

- Replay validates control-plane scheduling and drift mechanics using static
  fixtures; it cannot semantically adapt implementation to upstream edits.
  Live mode passes direct upstream artifacts and a filtered, sorted target
  context (16 KiB per file, 64 KiB total) to a provider, except at release
  readiness. Redaction is best effort; providers must be trusted and
  authorized. Adaptive generation and correctness are not guaranteed.
- These are single-node H2/SQLite, in-memory-cache, process-local rate-limit
  and in-memory-queue prototypes.
  Distributed deployment would need shared durable storage, rate limits and
  analytics infrastructure, such as appropriately engineered PostgreSQL,
  Redis and Kafka services, plus observability, TLS and operational controls.
- The default enterprise TTL cap changes the previous explicit one-year
  limit to 30 days; omitted TTLs remain non-expiring unless configured.
  Test environments and mocked DNS do not establish production latency SLAs.
- No production deployment, external provider run, independent security audit,
  or sustained load test was performed as part of this documentation review.
