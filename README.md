# Agentic SDLC orchestrator and URL shortener

This repository contains two layers: a governed SDLC control plane in
[`orchestrator/`](./orchestrator/) and a SQLite-backed URL shortener execution
workspace in [`target_service/`](./target_service/). Recorded scenario
artifacts and audit traces are in [`scenarios/`](./scenarios/). See the
[system architecture](./ARCHITECTURE.md) and
[engineering summary](./ENGINEERING_SUMMARY.md).

## Prerequisites

- Python 3.11 or newer; the application and tests use only the standard
  library. Run all commands below from the repository root.
- `curl` for the optional HTTP examples. Real public DNS resolution is needed
  for those examples; the tests mock destination DNS.
- Replay is offline. Live mode additionally requires a configured network
  API or the Copilot CLI; it may incur external service costs.

## Run the tests

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s orchestrator/tests -v
(cd target_service && python3 -m unittest discover -s tests -v)
```

The current suites contain 12 orchestrator and 27 service tests (39 total).
Run the service suite from its directory because its tests import `app`.
The testing node in a replay produces a recorded document; it does **not**
execute these commands.

## Replay the three scenarios

**Use a disposable target.** Replay applies complete replacement files after
the architecture approval, and rollback replaces the *entire* target
directory. Do not run these examples against a live database or an active
service. Back up important data and keep the live SQLite database and WAL
outside the target. Fixture baseline hashes are documented in the brownfield
and ambiguous architecture artifacts; the engine does not enforce them.

The following sequence starts with an empty target, then applies the
brownfield and enterprise fixtures to the preceding scenario's result.
`mktemp` creates a fresh workspace inside the repository.

```sh
DEMO="$(mktemp -d ./orchestrator/demo.XXXXXX)"
mkdir -p "$DEMO/target"

# 1. Greenfield
python3 -m orchestrator.main --mode replay \
  --fixture ./orchestrator/replay_artifacts.json \
  --target "$DEMO/target" --run-dir "$DEMO/greenfield"

# 2. Brownfield
python3 -m orchestrator.main --mode replay \
  --fixture ./orchestrator/replay_artifacts_brownfield.json \
  --target "$DEMO/target" --run-dir "$DEMO/brownfield"

# 3. Ambiguous requirement
python3 -m orchestrator.main --mode replay \
  --fixture ./orchestrator/replay_artifacts_ambiguous.json \
  --requirement "Make the link service safer and better for enterprise users." \
  --target "$DEMO/target" --run-dir "$DEMO/ambiguous"
```

At each prompt, review the printed artifact path, then enter `y`, `n`, or
`edit`; `edit` replaces the current artifact with lines ending in `.`.
Scenario 3 automatically adds a requirements gate because its requirements
artifact contains `[AMBIGUOUS]`. To observe **actual downstream re-execution**,
wait at its first release gate, edit `$DEMO/ambiguous/artifacts/requirements.md`
in another terminal, and approve release. Approve the repeated requirements,
architecture, and release gates; inspect
`$DEMO/ambiguous/audit_trace.jsonl` for `artifact_hash_drift` and
`node_invalidated`. An edit at the first requirements gate occurs before
downstream stages have run. Replay outputs remain static after edits.

For each run, the selected run directory contains `artifacts/`,
`audit_trace.jsonl`, and `metrics.json`. Use a fresh directory per run: audit
events append while metrics and artifacts are overwritten.

## Live scenarios

Live mode sends prompts to a provider and can replace target files. It does
not load the fixture or automatically provide the target source tree to the
agent. It passes the requirement and direct upstream artifacts, so results
may differ from replay and are not guaranteed to adapt to edits. Review
outputs and run tests independently. Use a disposable workspace and do not
send confidential code or secrets to a provider.

For the API provider, configure `ORCHESTRATOR_LLM_API_URL` (a public HTTPS
chat-completions endpoint), `ORCHESTRATOR_LLM_API_KEY`, and optionally
`ORCHESTRATOR_LLM_MODEL` in your approved secret environment. Alternatively,
install and authenticate the Copilot CLI and replace `--provider api` below
with `--provider copilot`. The three live examples use separate targets:

```sh
LIVE="$(mktemp -d ./orchestrator/live-demo.XXXXXX)"
mkdir -p "$LIVE/greenfield-target" "$LIVE/brownfield-target" "$LIVE/ambiguous-target"
cp -R ./target_service/. "$LIVE/brownfield-target/"
cp -R ./target_service/. "$LIVE/ambiguous-target/"

python3 -m orchestrator.main --mode live --provider api \
  --requirement "Build a guarded URL shortener with 302 redirects, SQLite, asynchronous analytics, tests, and documentation." \
  --target "$LIVE/greenfield-target" --run-dir "$LIVE/greenfield"
python3 -m orchestrator.main --mode live --provider api \
  --requirement "Add bulk shortening and buffered analytics while preserving existing URL shortener contracts." \
  --target "$LIVE/brownfield-target" --run-dir "$LIVE/brownfield"
python3 -m orchestrator.main --mode live --provider api --requirements-ambiguous \
  --requirement "Make the link service safer and better for enterprise users." \
  --target "$LIVE/ambiguous-target" --run-dir "$LIVE/ambiguous"
```

The copies represent the **current** service, not historical scenario
baselines. The CLI has no automatic service-code ingestion or test execution.

## Run and exercise the service

In one terminal, using a fresh local database:

```sh
SERVICE_DIR="$(mktemp -d ./orchestrator/http-demo.XXXXXX)"
SHORTENER_DATABASE="$SERVICE_DIR/shortener.sqlite3" python3 ./target_service/app.py
```

In another terminal:

```sh
curl -i -X POST http://127.0.0.1:8000/shorten \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/","alias":"demo123","ttl_seconds":3600}'
curl -i -X POST http://127.0.0.1:8000/shorten/batch \
  -H 'Content-Type: application/json' \
  -d '{"items":[{"url":"https://example.com/","custom_alias":"demo456"},{"url":"https://example.com/path"}]}'
curl -i http://127.0.0.1:8000/demo123
curl -i http://127.0.0.1:8000/stats/demo123
curl -i 'http://127.0.0.1:8000/health?analytics=1'
```

Use fresh aliases or a fresh database for repeated examples. Statistics are
eventually consistent; wait for the background flush if needed. These
examples assume default unauthenticated configuration; if `REQUIRE_API_KEY`
is enabled, add a valid `X-API-Key` header to creation and stats requests.
Stop the server with Ctrl-C. See the [service README](./target_service/README.md)
for configuration, security, and API details.
