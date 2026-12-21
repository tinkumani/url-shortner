# Orchestrator Architecture and Approved Change Scope

## Status

Approval required before implementation. This document is the plan artifact for
the requested Python 3.11+ orchestrator. No application code is authorized until
the human operator approves this document.

## Requirements

- **REQ-01 — Dependency graph:** Run `requirements -> architecture ->
  (implementation, testing, documentation) -> release_readiness`. The three
  middle nodes may execute concurrently and release readiness must wait for all
  three.
- **REQ-02 — Gates and HITL:** Every node has entry and exit gates. Pause for
  explicit `y/n/edit` human decisions on architecture sign-off and release
  readiness.
- **REQ-03 — Retries and recovery:** Allow an initial attempt plus at most three
  retries per node, injecting prior error feedback into each retry. Snapshot the
  target before the first node. Exhausted retries or a policy failure restore
  the target snapshot and stop the run safely.
- **REQ-04 — Dynamic re-planning:** SHA-256 hash each node artifact. Compare
  upstream artifact hashes before and after each HITL pause. On drift, preserve
  the human-edited artifact and rerun only its downstream dependents; do not
  rerun unrelated or upstream nodes.
- **REQ-05 — Audit and metrics:** Append transitions, node/output hashes,
  actor, approval, and correlation ID to `audit_trace.jsonl`. Write
  `metrics.json` with first-pass yield, retry and rollback counts, MTTR, and
  accumulated AI and human latency.
- **REQ-06 — Execution modes:** Replay mode must be deterministic and offline,
  consuming bundled recorded artifacts. Live mode may use either an LLM API or
  the Copilot CLI; credentials must come from the environment, never source.
- **POL-01 — Traceability:** Every generated Python module has a module
  docstring citing applicable requirement IDs and emits structured JSON logs
  with a `correlation_id`.
- **POL-02 — URL and path safety:** Reject unsafe URL schemes and private,
  loopback, or link-local destinations; constrain generated file paths to the
  target root; reject symlink escapes. No redirect or analytics endpoint is
  part of this orchestrator, so the 302 and asynchronous-analytics rules do not
  apply to its runtime.

## Design

### Components

- `state.py`: typed node/run/attempt state, dependency definitions, atomic
  artifact writes, artifact hashing, and run metadata.
- `guardrails.py`: public-HTTPS URL checks, target-path containment, initial
  target snapshot, output policy checks, rollback, and safe-stop signals.
- `telemetry.py`: correlation-aware JSON logging, append-only JSONL audit
  records, and final metrics serialization.
- `agents.py`: deterministic replay-artifact reader and opt-in live adapters
  for an LLM API or Copilot CLI. Live subprocess calls use argument arrays (no
  shell); API keys are read from environment variables.
- `engine.py`: dependency scheduler, node entry/exit gates, bounded attempts,
  parallel middle-stage barrier, HITL pauses, hash-drift invalidation, and
  rollback orchestration.
- `main.py`: CLI parsing, `--mode live|replay`, target/run paths, and user-facing
  error/status reporting.

The graph is a fixed DAG. Each node is eligible only after its declared
dependencies have succeeded. Each node's entry gate validates eligibility and
safe-stop state; its exit gate validates output shape and policy before marking
it successful. The three parallel nodes are submitted together, and the final
node cannot enter until all have exited successfully.

Agent outputs are persisted under the run directory, separate from the target.
Implementation outputs may include relative file changes; those are resolved
and checked under the target root before application. Human-editable artifacts
are kept in the run directory so the operator can edit them while execution is
paused. The target must already exist as a real directory; a missing target is
an explicit preflight error rather than an implicit creation.

### HITL and replanning

At architecture sign-off and release readiness, the CLI displays the artifact
path and accepts `y`, `n`, or `edit`. `edit` opens a bounded multiline entry in
the terminal; the operator ends input with a line containing only `.`. The
edited artifact is saved, rehashed, and checked by the exit gate before the
operator approves it. `n` is a policy refusal and triggers rollback/safe-stop.

Before pausing, the engine records hashes for completed upstream artifacts.
After the response, it recomputes them. Changed artifacts remain as edited;
their downstream dependency closure is invalidated and rerun. In the case of
changed requirements, architecture and all later dependents rerun, including a
fresh architecture approval. Sibling branches that do not depend on a changed
artifact remain valid. Drift discovered at release approval invalidates only
the affected downstream nodes and requires release approval again after
replanning.

### Recovery and observability

Before node execution, the engine snapshots the existing target tree into a
temporary sibling location. A failure after the fourth attempt or any policy
failure restores that snapshot and sets safe-stop, preventing further node
execution. Recovery uses a staged restore and retains the snapshot until the
restore succeeds. Snapshot/restore failures are surfaced as fatal errors and
are recorded; they are never reported as a successful rollback.

Each audit JSONL record is a single structured event with timestamp,
correlation ID, run ID, event/transition, node (when applicable), actor,
attempt, and artifact hash or approval (when applicable). Logs and audit data
exclude credentials. Metrics are written even on safe-stop. First-pass yield
is first-attempt successful nodes divided by nodes started; retry count is
attempts beyond each node's first attempt; MTTR is mean time from a node's first
failure to its recovery (successful retry or completed rollback), and is null
if there were no recoveries. AI and human latency are accumulated separately.

### Modes

- `--mode replay` reads the checked-in replay fixture, performs no network or
  subprocess calls, and produces the same stage outputs for the same inputs.
- `--mode live --provider api` uses a configured HTTPS API endpoint and an
  environment-provided key. The endpoint must pass URL and public-address
  validation.
- `--mode live --provider copilot` invokes the installed Copilot CLI without a
  shell and without granting broad tool permissions.

Only standard-library modules are needed. Python 3.11+ is required.

## Dependency-Ordered Implementation Plan

Only the following files are in scope after approval:

1. `state.py`: define node/run types, fixed graph, state/artifact helpers.
2. `telemetry.py`: correlation-aware structured logs, audit trace, metrics.
3. `guardrails.py`: URL/path policies, target snapshot and rollback.
4. `agents.py`: replay and live agent adapters.
5. `engine.py`: gates, retries, barrier, HITL, replanning, safe-stop.
6. `main.py`: executable CLI wiring and error handling.
7. `replay_artifacts.json`: deterministic offline outputs for all graph nodes.
8. `test_orchestrator.py`: focused standard-library tests for graph/barrier,
   gates/retries, rollback/safe-stop, drift replanning, replay determinism, and
   telemetry metrics.

`ARCHITECTURE.md` is the approval artifact. No other files, including files
under the target service, will be modified during implementation. Runtime
target mutations are limited to validated implementation outputs and are
protected by the snapshot/rollback mechanism.

## Validation

- Run `python3.11 -m unittest -v` from the project directory.
- Run a replay with a temporary target directory and verify deterministic
  artifacts, audit JSONL, metrics JSON, and the parallel-stage barrier.
- Exercise injected node failure/policy refusal and verify exact target
  restoration and safe-stop.
- Exercise edits to an upstream artifact during HITL and verify only dependent
  nodes rerun.
- Confirm replay works with network access disabled and no API credentials.
