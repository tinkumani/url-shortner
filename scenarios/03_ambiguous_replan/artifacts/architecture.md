# Scenario 3 Impact Analysis

## Status

Human approval is required before implementing this scenario. Setup must not
modify the real target service; fixture validation uses temporary copies.

## Existing behavior and proposed changes

- `target_service/app.py`: preserve the existing batch API, 302 redirects,
  eventual analytics, stats payloads and existing unauthenticated behavior.
  Add environment/server-configured API-key to tier mapping and optional
  required authentication on the two shortening routes and stats. Health
  and redirects remain public. Invalid supplied keys are rejected; valid
  keys get per-key standard or enterprise buckets with enterprise rate and
  capacity five times standard. Do not log keys. Anonymous callers retain
  per-peer rate limits. Configuration errors must fail explicitly.
- `target_service/app.py`: add an empty-by-default domain blocklist,
  normalized for case and trailing dots; block exact domains and subdomains
  on creation and redirection, in addition to existing public DNS and HTTP(S)
  checks. Invalid requests return `blocked_domain`; stored URLs newly blocked
  return the existing safe 410 response.
- `target_service/app.py`: enforce a configurable maximum TTL defaulting to
  2,592,000 seconds and optional default TTL. Missing TTL remains non-expiring
  unless the optional default is set. Explicit TTL above the maximum or at
  most zero returns `ttl_exceeded`. This intentionally tightens the previous
  one-year explicit maximum; pre-existing links are not changed. Malformed
  TTL types retain a client error. Batch failures remain per-item.
- `target_service/app.py`: accept safe request IDs or generate UUID4 IDs;
  echo `X-Request-ID` for responses and include request ID and a non-secret
  actor/tier in structured request events. Preserve the existing
  `X-Correlation-ID` behavior. Avoid trusting malformed header values.
- `target_service/tests/test_shortener.py`: retain all 19 existing tests and
  add focused API-key, tier, domain, TTL, header, log and regression tests.
- `target_service/README.md`: describe configuration, compatibility,
  credentials handling, audit IDs, rate limiting, and rollback.

## Orchestrator impact and task decomposition

- `orchestrator/engine.py`: recognize an explicit `[AMBIGUOUS]` marker in the
  generated requirements artifact, in addition to the existing flag, before
  architecture execution. Preserve hash-drift tracking and reapproval.
- `orchestrator/replay_artifacts_ambiguous.json`: six static replay nodes.
  Requirements identify uncertainty and structured questions; architecture
  describes the approved design, data flow and rollback; implementation
  contains full replacements for `app.py`, `tests/test_shortener.py`, and
  `README.md`. Testing and documentation nodes are descriptions, not
  executable tests or file writers. The existing `--fixture` alias suffices.
- `orchestrator/tests/test_orchestrator.py`: add focused tests proving the
  artifact marker opens the requirements gate and an upstream edit after
  execution causes hash drift, dependent invalidation and re-execution.

Static replay ignores edited upstream content and does not synthesize code.
Drift re-executes recorded artifacts, not semantic re-planning. Live mode
passes upstream artifacts to the agent, but does not guarantee adaptation.
The first requirements gate occurs before downstream nodes have run; to
demonstrate actual re-execution, edit requirements at the release gate and
approve again. Review the audit trace. Do not claim testing-node execution.

The fixture applies whole-file replacements without baseline checks. Record
the current target hashes and compare them before applying. The orchestrator
snapshots/restores the entire target directory: stop the service and keep
the live SQLite database and WAL outside the target or take a consistent
backup before running. On rejection/failure restore the snapshot; after
successful rollout restore previous application files if required. No schema
change is planned.

Approved setup file scope requested: this analysis, `orchestrator/engine.py`,
`orchestrator/tests/test_orchestrator.py`, and the scenario fixture. The
fixture-generated target scope is limited to the three target files above.
Do not remove or weaken existing tests.

## Recorded baseline SHA-256

- `app.py`: `d58c4ea9f721958e40c371a756120cdc1e9d57dbfcb971465a03c8db803d0e05`
- `tests/test_shortener.py`: `72d7f8227e45dd49b49ddf14ecbad4a6fc3eb002b60a66f041c9273d3517e655`
- `README.md`: `78c5364becb02d954adb584750af88013afec02bb6d454e739b926fe0a05aedf`

## Runtime configuration and request flow

Load SHORTENER_API_KEYS as a JSON key-to-tier object from secret configuration;
REQUIRE_API_KEY defaults to false. Protect POST shortening routes and stats,
reject invalid supplied keys on those routes, and keep redirect and health
public. Apply tier-specific per-key token buckets, with enterprise limits
five times standard; anonymous traffic retains the per-peer limiter.
Never log the key. BLOCKED_DOMAINS is a comma-separated case-insensitive
exact-and-subdomain set, checked after existing URL safety validation at
creation and again at redirect. MAX_TTL_SECONDS defaults to 2592000; optional
DEFAULT_TTL_SECONDS controls omitted TTL. TTL violations are client errors.
X-Request-ID is validated or generated, echoed and recorded with actor tier.
Structured logging keeps the existing correlation ID. SQLite schema and
analytics queue are unchanged.

At release, edit requirements via the displayed run artifact path, then
approve: SHA-256 drift invalidates its downstream closure and causes the
requirements gate, architecture, and dependent stages to run again. Replayed
outputs are static and not adapted to the edit. Review the audit JSONL and
run the service tests independently; replay testing is not a test runner.
