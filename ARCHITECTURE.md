# System architecture

The approved audit-hardening changes are described in
[`IMPACT_ANALYSIS.md`](./IMPACT_ANALYSIS.md).

## Java 17+ Maven workspace

**Status: wrapper revision approved by the operator.** The existing Python
orchestrator and `target_service/` described below remain in place; the new
Java target is the distinct directory `target-service/`.

### Modules and generation boundary

```text
pom.xml                         Maven parent; Java 17; aggregates both modules
  orchestrator/                 Java control plane alongside existing Python
    src/main/resources/         offline replay generation templates
  target-service/               Spring Boot 3.3, Spring Data JPA, H2
    pom.xml                     service module descriptor
    src/                        generated service and tests after approval
```

The root parent builds `orchestrator` and `target-service`. A checked-in Maven
Wrapper launches Maven 3.9.9 using Java; no global Maven installation is
required. The first run downloads the Maven distribution and Maven dependencies
from their configured repositories, so an approved network connection or a
pre-populated cache is required. The service-local wrapper delegates to the
root wrapper. The control plane
uses the JDK, JUnit Jupiter for tests, and the Maven exec plugin; it does not
depend on Spring. The service module uses the requested Spring Boot web,
validation, data-JPA, H2 and test dependencies. Maven resolves these
dependencies, so initial builds require an available local cache or network
access to an approved repository.

Replay uses checked-in generation templates and does not require an LLM.
Live mode requires an explicitly configured provider; missing configuration
must produce an actionable error, not silently fall back to replay. Live
output must pass the same gates and cannot be assumed correct. Credentials
come from environment or an approved secret store, never source or audit logs.

### Control plane and state machine

```text
REQUIREMENTS -> ARCHITECTURE --approval--> IMPLEMENTATION -> TESTING --+
                                      +--> DOCUMENTATION --------------+--> RELEASE_READINESS
```

Both graphs make testing depend on implementation, while documentation can
run concurrently with implementation. A synchronization barrier waits for both testing and
documentation before release readiness. Stages have immutable run-state
snapshots, dependency-aware entry checks and output-specific exit checks.
`CompletableFuture` executes eligible work in parallel while preserving the
dependency barrier.

The requirements gate is interactive for the ambiguous scenario; architecture
and release readiness always require `y`, `n`, or `edit`. Architecture must
be approved before generated service or test files are applied. The testing
stage generates the integration tests only after implementation completes,
then executes `./mvnw -f target-service/pom.xml test`; a nonzero exit is a testing
failure, not successful validation. Preserve and independently verify any
pre-existing tests; do not remove or weaken them to make a run pass.

Each stage has one initial attempt and at most three retries. Retryable
generation/output-validation failures include prior error feedback. Optional,
explicitly configured fallback gets one attempt after primary exhaustion or
generated-output policy rejection and passes the same exit gates. Test
integrity failures, failed mandatory tests, unsafe filesystem operations,
human refusal and failed recovery stop the run safely. With Java fallback
enabled, target-affecting attempts serialize to isolate their rollback
snapshots; default execution retains concurrent generation.
Record failure, retry and recovery times for MTTR. Before mutating the target,
create a staged snapshot in a sibling directory and atomically publish the
completed snapshot on the same filesystem. Rollback stages a restored copy and
uses same-filesystem renames, retaining the original snapshot if restoration
fails. Directory replacement is not a transaction across process crashes or
concurrent writers: stop the service and keep live H2 files outside the target.

Hash stage artifacts with SHA-256, record decision lineage and compare
upstream hashes around human pauses. Changes invalidate only the downstream
dependency closure, which is rescheduled and reapproved as applicable. A
static replay can demonstrate invalidation and re-execution but cannot adapt
its recorded source to arbitrary edits; live generation is not guaranteed to
adapt or produce correct code.

### Policies and observability

Guardrails reject hardcoded secrets, unrestricted network rules such as
`0.0.0.0/0`, permanent `301` redirects and generated paths escaping the
approved target, including symlink escapes. These checks are a defense in
depth, not a complete secret scanner or sandbox. Generated files must stay
within the task scope approved here. The orchestrator appends JSON events to
`audit_trace.jsonl` with timestamps, run/correlation IDs, stage, actor,
decision, status, attempt and hashes as applicable. New streams have a
`prev_hash` of 64 zeroes on the first event and the SHA-256 of the previous
exact UTF-8 JSONL line including its newline thereafter. New runs require a
fresh stream; existing historical streams are not rewritten. Verification
classifies old unchained streams as `legacy_unchained`. Approval events include
the operator-supplied `approver_id` and optional note. The unkeyed chain does
not authenticate identity or prevent replacement or truncation without an
external trusted checkpoint. `metrics.json` tracks first-pass yield, retries,
fallbacks, rollbacks, MTTR and separate AI/human elapsed times. Do not put
secrets in approval notes.

Live stages other than release readiness receive a sorted target text context
bounded to 16 KiB per file and 64 KiB overall, with truncation markers. Common
secret files and recognizable assignments are filtered or redacted, but this
is best effort and is not a confidentiality guarantee. The provider executable
must be trusted and authorized to receive the selected context.

### Spring Boot service design

`UrlShortenerController` accepts `POST /shorten` and up to 50 independently
validated items at `POST /shorten/batch`; batch responses retain input order
and per-item success/error results. `GET /{code}` returns `302 Found` with
`Cache-Control: no-store`; missing or expired codes are rejected.
`GET /stats/{code}` reads persisted statistics, and
`GET /health?analytics=1` exposes queue/backpressure counters.

`UrlMapping` is a JPA entity with a unique short-code index, destination,
creation/expiration timestamps and click count; `UrlMappingRepository`
provides persistence through Spring Data JPA to H2. `UrlShortenerService`
generates Base62 codes, handles collisions and applies a maximum 30-day TTL.
An omitted TTL remains non-expiring unless explicitly configured otherwise.
By default, accept only HTTPS destinations; reject unsafe schemes,
credentials, blocked domains and hosts resolving to loopback, private,
link-local or otherwise non-public addresses. Resolve and re-check before
redirect; the service redirects and does not fetch destination content.

The redirect path offers click events to a **bounded** `LinkedBlockingQueue`
without blocking or doing analytics database writes. An `@Scheduled`
background flusher writes batches; overflow and persistence failures are
logged/counted and do not delay redirects. Graceful shutdown drains pending
work where possible. Stats are eventually consistent; in-memory queued events
may be lost on overflow, flush failure or process termination. Integration
tests exercise H2 persistence, endpoint behavior, safety checks, batch
partial failures and asynchronous flush behavior.

The Java service also applies process-local token buckets to creation and
stats: enterprise keys have capacity 150 and refill 15/second, while standard
keys and anonymous IPs have capacity 30 and refill 3/second. Overflow returns
429 and exhausted bucket capacity returns 503; redirects and health are not
throttled. The documentation stage owns the scenario-specific `openapi.yaml`.

### Proposed file-level task decomposition

After approval, the following files are in scope; existing Python and scenario
files are not to be removed or weakened:

1. `pom.xml`, `orchestrator/pom.xml`, and `target-service/pom.xml`.
2. `orchestrator/src/main/java/com/agentic/orchestrator/Model.java`,
   `Guardrails.java`, `Telemetry.java`, `Engine.java`, and
   `OrchestratorApplication.java`.
3. Replay templates under `orchestrator/src/main/resources/templates/` for the
   generated service application, entity, repository, service, controller,
   H2 configuration, and integration test listed in item 5.
4. `orchestrator/src/test/java/com/agentic/orchestrator/OrchestratorEngineTest.java`
   for bounded retry/recovery, rollback/safe-stop and hash-drift tests.
5. **Generated only after interactive architecture approval:**
   `target-service/src/main/java/com/agentic/shortener/UrlShortenerApplication.java`,
   `UrlMapping.java`, `UrlMappingRepository.java`, `UrlShortenerService.java`,
   `UrlShortenerController.java`, `target-service/src/main/resources/application.properties`,
   and `target-service/src/test/java/com/agentic/shortener/UrlShortenerIntegrationTest.java`.
6. `README.md` for Java build, scenario and verification instructions, while
   retaining instructions for the existing Python workspace.
7. Root `mvnw`, `.mvn/wrapper/maven-wrapper.properties`, and
   `.mvn/wrapper/maven-wrapper.jar`: a Maven Wrapper configured for Maven
   3.9.9, with distribution integrity verification. The wrapper JAR provides
   Java-based bootstrapping without requiring a global Maven, curl, or unzip.
   `target-service/mvnw` delegates to the root wrapper.

Validation after implementation: run the orchestrator JUnit suite; verify the
initial target has no source; run a replay in an isolated workspace with
human gate decisions; confirm the testing exit gate runs the target Maven
tests; and exercise retries, rollback and upstream drift. Report any missing
Maven, dependency, live-provider or network prerequisites explicitly.

Run `./mvnw -f orchestrator/pom.xml test` for the control-plane suite and
`./mvnw test` for the full reactor.

## Existing Python workspace

## Two layers

```text
Control plane: orchestrator/
  CLI -> replay fixture OR live agent -> scheduler, gates, HITL, telemetry
                                            |
                        approved implementation files (relative paths)
                                            v
Execution workspace: target_service/
  HTTP handler -> validation / rate limiting -> SQLite + in-memory cache
       |                                             ^
       +-- 302 redirect -> bounded analytics queue --+ (background batches)
```

The control plane runs a fixed dependency graph and writes full file contents
from an implementation artifact into the target. It snapshots the target
before execution. The target service is independent of the orchestrator at
runtime. Replay is deterministic fixture lookup; live mode invokes an API or
Copilot CLI. See [`orchestrator/ARCHITECTURE.md`](./orchestrator/ARCHITECTURE.md)
for the original orchestrator design and
[`target_service/README.md`](./target_service/README.md) for service details.

## DAG and gates

```text
requirements -> architecture -> implementation -> testing -------+
                             \-> documentation --------------------+-> release_readiness
```

Each node moves from pending to running to succeeded or failed. Entry checks
require succeeded dependencies and no safe-stop; exit checks require nonempty
policy-valid output and, for implementation, a JSON `files` map. Implementation
and documentation may run concurrently; testing follows implementation, and
release waits for all three. Only implementation applies files. The testing
gate runs target `unittest` discovery and fails on errors, timeout, zero tests,
or an all-skipped suite.
Existing test files are protected by SHA-256 baseline comparisons; new tests
must be separate files. Replay and live outputs use the same policy gates.

An `[AMBIGUOUS]` requirements artifact or `--requirements-ambiguous` opens a
requirements HITL gate. Architecture and release readiness always require
human `y`, `n`, or `edit`. Implementation follows architecture approval,
before release approval. Human rejection safe-stops immediately; retryable failures have one initial
attempt and at most three retries with prior error feedback. A policy rejection
is terminal unless fallback is explicitly enabled. When enabled, one fallback
attempt follows primary exhaustion or a generated-output policy rejection;
integrity and mandatory-test failures remain terminal.
Terminal failures restore the pre-run directory snapshot; rollback failure is
surfaced.

Artifacts are SHA-256 hashed. During a HITL pause the engine compares existing
artifact hashes before and after the interaction, records drift, and
invalidates the changed node's downstream dependency closure. Already
completed affected stages can rerun; unrelated stages remain unchanged.
Replay will re-emit the same fixture outputs, not synthesize code from edits.
Live mode receives direct upstream artifacts but semantic adaptation is not
guaranteed. The engine is not an autonomous semantic planner.

## Telemetry

`audit_trace.jsonl` is append-only within a fresh run directory. Each JSON record
has `timestamp`, `correlation_id`, `run_id`, `event`, and `actor`; relevant
events add `node`, `attempt`, transition statuses, hashes, approval or
failure fields. Events include node transitions, barrier, HITL approvals,
hash drift, invalidation, retry, safe-stop and rollback. `metrics.json` is
rewritten with `run_id`, `correlation_id`, `first_pass_yield`, `nodes_started`,
`first_pass_successes`, `retry_count`, `fallback_count`, `rollback_count`, `mttr_seconds`,
`ai_latency_seconds`, and `human_latency_seconds`. MTTR is null when no
recovery is recorded. Metrics are process-local aggregates; re-executed nodes
are counted again. Logs are JSON on stderr.

## Boundaries and limitations

The service validates HTTP(S) destinations and public DNS answers on creation
and again before redirect, with optional domain blocking. Orchestrator output
paths are constrained to the target and checked for symlink escapes. These
checks and test-integrity baselines are not a sandbox or proof of test quality.
The snapshot covers the whole target directory, so stop the service and keep
live SQLite data and WAL outside it before running. A run directory should be
outside the target and unique per run.
