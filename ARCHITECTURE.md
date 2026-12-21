# System architecture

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
requirements -> architecture -> +-> implementation -+
                                 +-> testing --------+-> barrier -> release_readiness
                                 +-> documentation --+
```

Each node moves from pending to running to succeeded or failed. Entry checks
require succeeded dependencies and no safe-stop; exit checks require nonempty
policy-valid output and, for implementation, a JSON `files` map. The three
middle nodes run concurrently; release waits for all three. Only implementation
applies files. Testing and documentation outputs are artifacts, not automatic
test execution or separate file writes.

An `[AMBIGUOUS]` requirements artifact or `--requirements-ambiguous` opens a
requirements HITL gate. Architecture and release readiness always require
human `y`, `n`, or `edit`. Implementation follows architecture approval,
before release approval. Human rejection or a policy violation safe-stops
immediately; other failures have one initial attempt and at most three retries
with prior error feedback. Terminal failures restore the pre-run directory
snapshot; rollback failure is surfaced.

Artifacts are SHA-256 hashed. During a HITL pause the engine compares existing
artifact hashes before and after the interaction, records drift, and
invalidates the changed node's downstream dependency closure. Already
completed affected stages can rerun; unrelated stages remain unchanged.
Replay will re-emit the same fixture outputs, not synthesize code from edits.
Live mode receives direct upstream artifacts but semantic adaptation is not
guaranteed. The engine is not an autonomous semantic planner.

## Telemetry

`audit_trace.jsonl` is append-only within a run directory. Each JSON record
has `timestamp`, `correlation_id`, `run_id`, `event`, and `actor`; relevant
events add `node`, `attempt`, transition statuses, hashes, approval or
failure fields. Events include node transitions, barrier, HITL approvals,
hash drift, invalidation, retry, safe-stop and rollback. `metrics.json` is
rewritten with `run_id`, `correlation_id`, `first_pass_yield`, `nodes_started`,
`first_pass_successes`, `retry_count`, `rollback_count`, `mttr_seconds`,
`ai_latency_seconds`, and `human_latency_seconds`. MTTR is null when no
recovery is recorded. Metrics are process-local aggregates; re-executed nodes
are counted again. Logs are JSON on stderr.

## Boundaries and limitations

The service validates HTTP(S) destinations and public DNS answers on creation
and again before redirect, with optional domain blocking. Orchestrator output
paths are constrained to the target and checked for symlink escapes. These
checks do not provide full isolation or automatic test-integrity enforcement.
The snapshot covers the whole target directory, so stop the service and keep
live SQLite data and WAL outside it before running. A run directory should be
outside the target and unique per run.
