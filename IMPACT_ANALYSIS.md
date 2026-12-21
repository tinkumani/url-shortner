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
