# Audit hardening impact analysis

Status: reviewed and explicitly approved by the operator.

## Scope and compatibility

This change hardens the Java and Python control planes and differentiates the
Java replay scenarios. It does not directly replace either checked-in target
service. Generated service changes are applied only by a separately approved
orchestrator run. Existing tests must not be deleted or weakened.

### Java scenario outputs

* Greenfield generates the core URL-shortening, temporary redirect, stats and
  health contracts, with its own integration tests.
* Brownfield retains those contracts and adds ordered, per-item batch results
  for at most 50 URLs and bounded, non-blocking buffered analytics.
* Ambiguous retains the earlier contracts and adds configurable blocked
  domains, a maximum 30-day TTL, and optional fail-closed API-key checks.
  Creation and stats remain accessible without a key by default; when a key is
  supplied it must match an externally configured key, and when authentication
  is required those endpoints reject missing keys. Redirects and health remain
  public. Test-only example keys may be supplied in test configuration; real
  credentials are never checked in.

Scenario tests are separate files: the greenfield test remains unchanged when
brownfield and enterprise tests are added. Replay remains static and cannot
adapt semantically to arbitrary upstream edits. HTTPS/public-address checks
and revalidation before redirect remain in place.

### Test integrity and gate parity

Both control planes protect pre-existing target test files byte-for-byte using
SHA-256 baselines and before/after checks. Overwrites with identical bytes are
allowed; changing, moving or deleting a protected test fails the gate and
triggers normal safe-stop/rollback. New tests must use separate files and
cannot introduce disabled/ignored tests. Validation applies to replay and live
outputs through the same gate, including content and path checks.

The implementation must define and test test-file discovery for the supported
Java and Python target layouts, including nested test directories, and fail
closed on inaccessible files or unsafe symlinks. Existing disabled tests are
not silently removed or changed. Text checks for newly disabled tests are
defense in depth, not a proof of semantic test integrity. Baseline comparison
does not sandbox agents, providers, test code, or concurrent external writers;
run only trusted code and avoid concurrent target mutations.

Existing Python replay fixtures may attempt to replace target test files.
Where a fixture would modify a protected file, the run must fail clearly
rather than overwrite it. Fixture updates, if necessary, must preserve the
original tests and place additions in separately named files.

### Python execution ordering and test gate

```text
requirements -> architecture -> implementation -> testing -------+
                             \-> documentation --------------------+-> release_readiness
```

Implementation and documentation may run concurrently; testing starts only
after implementation has succeeded and its files are applied. Release waits
for implementation, testing and documentation. Dependency-aware scheduling
and hash-drift invalidation must preserve this ordering across re-execution.

The testing exit gate runs Python `unittest` discovery against the staged
target's tests using the current interpreter and the target as working
directory. A nonzero result, discovery/import error, timeout, or zero tests
is a gate failure; zero tests reports `Quality Gate Violation: Zero tests
discovered in target directory`. Tests run against the actual target state
after implementation, not a generated report. Retry behavior and terminal
rollback remain explicit, with no silent success on failed execution.

## Proposed task decomposition and file boundaries

After explicit approval, changes are limited to these paths:

1. `orchestrator/state.py`, `orchestrator/engine.py`, and
   `orchestrator/guardrails.py`: Python dependency graph, scheduling, test
   execution, integrity baselines, and shared replay/live policy enforcement.
2. `orchestrator/tests/test_orchestrator.py`: preserve existing test coverage
   and add focused ordering, immutable-test, live/replay parity, zero-test,
   failed-test, timeout, and rollback regression cases. Update only assertions
   or fixtures made obsolete by the intentional DAG/gate change.
3. `orchestrator/replay_artifacts.json`,
   `orchestrator/replay_artifacts_brownfield.json`, and
   `orchestrator/replay_artifacts_ambiguous.json`: only if required to make
   generated additions compatible with immutable pre-existing tests.
4. `orchestrator/src/main/java/com/agentic/orchestrator/Guardrails.java`,
   `orchestrator/src/main/java/com/agentic/orchestrator/Engine.java`, and
   `orchestrator/src/main/java/com/agentic/orchestrator/OrchestratorApplication.java`:
   shared gates, integrity protection, and scenario-aware template selection.
5. Java templates, all under `orchestrator/src/main/resources/templates/`:
   * Existing `UrlMapping.java.txt`, `UrlMappingRepository.java.txt`,
     `UrlShortenerApplication.java.txt`, `UrlShortenerService.java.txt`,
     `UrlShortenerController.java.txt`, `application.properties.txt`, and
     `UrlShortenerIntegrationTest.java.txt`.
   * New `greenfield/UrlShortenerService.java.txt`,
     `greenfield/UrlShortenerController.java.txt`,
     `brownfield/UrlShortenerService.java.txt`,
     `brownfield/UrlShortenerController.java.txt`,
     `ambiguous/UrlShortenerService.java.txt`,
     `ambiguous/UrlShortenerController.java.txt`,
     `BrownfieldBatchTest.java.txt`, and `EnterpriseHardeningTest.java.txt`.
6. `orchestrator/src/test/java/com/agentic/orchestrator/OrchestratorEngineTest.java`:
   add focused integrity, gate parity, scenario-output and regression tests
   without removing existing checks.
7. `README.md`, `ARCHITECTURE.md`, and `ENGINEERING_SUMMARY.md`: update directly
   affected DAG, scenario, test-gate and limitation descriptions.
8. Generated outputs in an operator-approved run may touch only the Java
   target's `src/main/java/com/agentic/shortener/` application, entity,
   repository, service and controller; `src/main/resources/application.properties`;
   and `src/test/java/com/agentic/shortener/UrlShortenerIntegrationTest.java`,
   `BrownfieldBatchTest.java`, and `EnterpriseHardeningTest.java`. A protected
   pre-existing test may never be changed.

The approved decomposition does not authorize direct edits to the checked-in
`target-service/` or `target_service/` application and test files during
implementation. Scenario verification uses isolated copies inside the
repository workspace.

## Validation and rollback

Run `./mvnw test`,
`python3 -m unittest discover -s orchestrator/tests -v`, and
`(cd target_service && python3 -m unittest discover -s tests -v)`. Additionally
exercise each Java replay scenario in an isolated target and run the generated
Maven tests, including earlier-scenario tests for cumulative scenarios.
Exercise both live and replay policy paths with controlled test agents rather
than requiring an external model. Report actual results and environment or
network limitations.

Failures in integrity checks or target test execution must prevent release and
restore the pre-run target snapshot. Rollback failure must be surfaced, not
reported as success. Retain the snapshot if recovery fails.

---

# Proposed critical and governance audit changes

**Status: reviewed and explicitly approved by the operator.** The approval
above applies to the earlier audit-hardening scope; this approval applies to
the file-level scope below.

## Current behavior and impact

* Both engines already run target tests after implementation in replay and
  live modes. Python invokes `unittest`; Java invokes the root Maven Wrapper
  with `-DfailIfNoTests=true`. Neither engine currently has a fallback adapter.
* Both audit writers append unchained JSONL. Approval records do not identify
  an approver or include an approval note.
* Live adapters receive upstream artifacts but not a bounded snapshot of the
  target. Java's documentation stage currently emits text only and is forbidden
  from writing files.
* The checked-in Java target has no API-key authentication. The ambiguous
  Java replay template already has optional API-key authentication; the
  greenfield and brownfield templates do not. Existing target tests must stay
  byte-for-byte unchanged.

## Fallback control

1. Add opt-in `--allow-fallback` to both CLIs. Java accepts a separate
   `--fallback-command`; Python accepts a separate `--fallback-provider`
   compatible with its existing live-provider configuration. Requesting
   fallback without a usable adapter is a configuration error. Default
   behavior remains unchanged when fallback is not enabled.
2. After exhausted primary attempts, or a generated-output policy failure,
   invoke the fallback adapter once for the failing node, passing the failure
   feedback and the same approved context. Emit `fallback_invoked`, increment
   `fallback_count`, and subject the fallback result to the identical entry,
   content, path, immutable-test and testing gates as primary output.
3. If fallback fails, safe-stop and restore the target snapshot. Fallback
   cannot override a human rejection, broken test-integrity baseline, unsafe
   filesystem state, or a failed mandatory test. Existing retry ceilings and
   test immutability remain in force. A partial failed attempt must not leave
   unvalidated output in a successful fallback result; any staging and
   concurrency changes must preserve independent documentation and
   implementation work.

## Audit chain and approvals

* New audit streams begin with a 64-zero `prev_hash`. Each later record
  contains the SHA-256 digest of the exact preceding UTF-8 JSONL line,
  **including its newline**. Serialization, predecessor calculation and
  append are synchronized so parallel stages cannot fork a stream.
* Existing historical logs in `runs/` and `scenarios/` remain unchanged.
  New runs require a fresh audit stream; do not silently append a new genesis
  to an existing stream. A verifier reports old records lacking `prev_hash`
  as `legacy_unchained` and reports malformed or mismatched chained records
  explicitly.
* Add `--approver`, defaulting to `$USER`, and an optional approval note.
  Record `approver_id` and the note on `human_approved` events while retaining
  existing audit events for compatibility. Missing identity is an explicit
  error, not a fabricated identity.
* An unkeyed hash chain alone cannot authenticate an approver or detect
  complete rewriting or tail truncation without a trusted external checkpoint.
  The identity is operator-supplied, not independently authenticated.

## Live target context and test gates

* For live `REQUIREMENTS`, `ARCHITECTURE`, `IMPLEMENTATION`, `TESTING`, and
  `DOCUMENTATION`, include a deterministic target snapshot sorted by relative
  path. Omit it from `RELEASE_READINESS`. Render a manifest with included file
  count and bytes, followed by sections:
  `=== TARGET FILE: <relative/path> ===`, content, and `=== END FILE ===`.
* Include only text `.java`, `.py`, `.xml`, `.yml`, `.yaml`, `.properties`,
  `.md`, and `.json` files. Exclude `.git/`, `target/`, `__pycache__/`, binary
  files, databases, `.env`, names containing `secret` or `credential`, and
  `.key`/`.pem` files. Do not follow symlinks. Scrub recognizable
  `SECRET_KEY`, `API_KEY`, and `PASSWORD` assignments before prompt delivery.
* Cap each file at 16 KiB and the entire rendered context, including headers
  and truncation markers, at 64 KiB. Preserve valid UTF-8 and report truncation
  explicitly. When the total cap is reached include both requested markers:
  `[TRUNCATED_CONTEXT_BUDGET]` and
  `[TRUNCATED: 64KB CONTEXT BUDGET REACHED]`. Report per-file truncation too.
  Serialize context reads against orchestrator file writes so a snapshot does
  not observe a partially written generated file.
* Context and notes must not be copied to telemetry or routine logs. Filename
  filtering and regex scrubbing cannot guarantee removal of all secrets or
  confidential source. Live providers and their executables must be trusted;
  this is not a sandbox. Validation uses synthetic fixtures and mocked/local
  providers, not real repository source sent to an external service.
* Preserve mandatory target execution in both modes: Python `unittest` and
  Java `./mvnw ... test`. Fail closed on test failures, errors, timeouts, and
  zero executed tests. Tests must also cover all-skipped and stale-report
  cases so an old or empty result cannot satisfy the gate.

## Java rate limiting and OpenAPI

* Apply a thread-safe, bounded, per-client token bucket to `POST /shorten`,
  `POST /shorten/batch`, and `GET /stats/{code}`. Redirects and health remain
  public and unthrottled. A batch request consumes one request token.
* Authenticated enterprise keys receive capacity 150 and refill 15 tokens/s;
  standard keys and unauthenticated remote IPs receive capacity 30 and refill
  3 tokens/s. Use configured keys and tiers, never hardcoded credentials;
  `ent-key-001` and `std-key-001` are test-only examples. A valid key is
  bucketed by key; otherwise use `ip:<remote-address>`. Preserve the existing
  ambiguous-template policy that rejects supplied invalid keys.
* On exhaustion return HTTP 429 with
  `{"error":"rate_limit_exceeded"}`. Bound bucket state and make saturation
  explicit rather than silently granting unlimited access. Use a monotonic
  clock and do not trust forwarded IP headers without an explicit trusted-proxy
  configuration. This process-local limiter is not a distributed quota.
* Apply the limiter to the checked-in Java target and generated Java
  scenarios. Preserve existing endpoints, 302 redirects, URL validation,
  async analytics, and authentication defaults.
* Permit the Java `DOCUMENTATION` stage to generate only `openapi.yaml` under
  the target root, through the same safe-path, content and snapshot policies.
  Generate a scenario-appropriate OpenAPI contract describing existing
  endpoints, request/response shapes, authentication where applicable, rate
  limits and 429 responses. The documentation stage owns that file; concurrent
  implementation must not overwrite it. The checked-in target receives a
  corresponding contract.

## Proposed file-level decomposition

Following explicit approval, changes for this proposal are limited to:

1. Python control plane: `orchestrator/main.py`, `orchestrator/agents.py`,
   `orchestrator/engine.py`, `orchestrator/state.py`,
   `orchestrator/guardrails.py`, `orchestrator/telemetry.py`, and, if needed,
   a new `orchestrator/context.py` for shared bounded-context logic.
2. Java control plane:
   `orchestrator/src/main/java/com/agentic/orchestrator/Engine.java`,
   `Guardrails.java`, `Model.java`, `OrchestratorApplication.java`, and
   `Telemetry.java`; optionally a new `TargetContext.java` in that directory.
3. Java replay resources: `orchestrator/src/main/resources/templates/` files
   `application.properties.txt`, `UrlShortenerApplication.java.txt`,
   `UrlShortenerController.java.txt`, `UrlShortenerService.java.txt`,
   `greenfield/UrlShortenerController.java.txt`,
   `brownfield/UrlShortenerController.java.txt`,
   `ambiguous/UrlShortenerController.java.txt`; new
   `TokenBucket.java.txt`, `RateLimitFilter.java.txt`, and scenario-specific
   OpenAPI template files under `greenfield/`, `brownfield/`, and `ambiguous/`.
   Existing generated test files remain unchanged; any new generated tests
   use separate files.
4. Checked-in Java target:
   `target-service/src/main/java/com/agentic/shortener/UrlShortenerController.java`,
   `UrlShortenerService.java`, new `TokenBucket.java` and
   `RateLimitFilter.java` in that directory,
   `target-service/src/main/resources/application.properties`, and new
   `target-service/openapi.yaml`. No checked-in existing target test file may
   be edited or deleted.
5. Tests: `orchestrator/tests/test_orchestrator.py`,
   `orchestrator/src/test/java/com/agentic/orchestrator/OrchestratorEngineTest.java`,
   and new focused tests
   `target-service/src/test/java/com/agentic/shortener/RateLimitTest.java` and
   `orchestrator/src/main/resources/templates/RateLimitTest.java.txt`.
   Existing assertions must not be removed or weakened.
6. Directly affected documentation: `ARCHITECTURE.md`, `README.md`,
   `ENGINEERING_SUMMARY.md`, and this `IMPACT_ANALYSIS.md`.
   Historical `runs/` and `scenarios/` records are outside the change scope.

## Validation and rollback

Run `./mvnw test`,
`python3 -m unittest discover -s orchestrator/tests -v`, and
`(cd target_service && python3 -m unittest discover -s tests -v)`. Exercise
fallback success and failure, disabled fallback, output-policy rejection,
test-integrity failures, rollback, event counts, audit-chain verification and
legacy classification, bounded/scrubbed context, approval metadata, and
zero-test/all-skipped failure. Exercise Java tier refill, per-key/IP
isolation, concurrency, 429 shape, public redirect/health, and generated
OpenAPI in isolated scenario targets. No real credentials or repository source
are sent to an external provider during validation.

On terminal failure restore the snapshot and surface rollback failure.
Document that H2/SQLite, in-memory token buckets, async buffers and local logs
are single-node prototype components; a production design would require
appropriately engineered distributed persistence, messaging such as Kafka,
shared rate limiting and externally anchored audit evidence.
