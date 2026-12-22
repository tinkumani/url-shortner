# Agentic SDLC orchestrator and URL shortener

## Evaluator Quick-Start & Repository Map

| What to assess | Location and entry point |
| --- | --- |
| Canonical branch | `main` |
| **Primary submission:** Java 17+, Spring Boot 3.3 and H2 | [`orchestrator/`](./orchestrator/) Java control plane, [`target-service/`](./target-service/) service, and recorded [`runs/`](./runs/). Run `./mvnw test` from the repository root. |
| **Reference prototype:** Python 3.11+, zero third-party dependencies | [`orchestrator/`](./orchestrator/) `*.py` control plane, [`target_service/`](./target_service/) service, and recorded [`scenarios/`](./scenarios/). See [Python tests](#run-the-python-tests). |
| Production migration | [Production architecture blueprint](./PRODUCTION_BLUEPRINT.md), a proposed design rather than a deployed implementation. |

This repository contains Java and Python versions of an agentic SDLC
orchestrator and URL shortener. The Java Maven modules are
[`orchestrator/`](./orchestrator/) and [`target-service/`](./target-service/);
their recorded runs are in [`runs/`](./runs/). The original Python control
plane also lives in `orchestrator/`, with its SQLite-backed target in
[`target_service/`](./target_service/) and runs in [`scenarios/`](./scenarios/).
See the [system architecture](./ARCHITECTURE.md) and
[engineering summary](./ENGINEERING_SUMMARY.md).

## Java Maven workspace

The Java control plane uses JUnit 5; the target uses Spring Boot 3.3.13,
Spring Data JPA and H2. Java 17+ and a POSIX shell are required. The
checked-in Maven Wrapper downloads Maven 3.9.9 and dependencies on first
use; global Maven is not required.

```sh
./mvnw test
./mvnw -f orchestrator/pom.xml test
./mvnw -f target-service/pom.xml test
```

The current workspace now has generated target sources and tests. The
Java `TESTING` stage runs `./mvnw -f <target>/pom.xml -DfailIfNoTests=true
test` after implementation and before release approval.

### Java replay scenarios

**Use a disposable target:** replay can replace generated application files
after architecture approval, and failure or rejection restores the entire
target snapshot. Stop the service and keep live H2 data outside the target.
The following commands create a fresh Maven target under the repository,
then run each scenario with its own audit directory:

```sh
JAVA_DEMO="$(mktemp -d ./orchestrator/java-demo.XXXXXX)"
mkdir -p "$JAVA_DEMO/target-service"
cp pom.xml "$JAVA_DEMO/pom.xml"
cp target-service/pom.xml "$JAVA_DEMO/target-service/pom.xml"

./mvnw -f orchestrator/pom.xml compile exec:java \
  -Dexec.args="--scenario greenfield --mode replay --target $JAVA_DEMO/target-service --run-dir $JAVA_DEMO/01_greenfield"
./mvnw -f orchestrator/pom.xml compile exec:java \
  -Dexec.args="--scenario brownfield --mode replay --target $JAVA_DEMO/target-service --run-dir $JAVA_DEMO/02_brownfield"
./mvnw -f orchestrator/pom.xml compile exec:java \
  -Dexec.args="--scenario ambiguous --mode replay --target $JAVA_DEMO/target-service --run-dir $JAVA_DEMO/03_ambiguous_replan"
```

Review the artifact path shown at each prompt and respond `y`, `n`, or
`edit` (finish replacement text with `.`). The ambiguous scenario adds a
requirements gate. To demonstrate actual re-execution, edit
`$JAVA_DEMO/03_ambiguous_replan/artifacts/requirements.md` in another terminal
while the first release gate is waiting; approve and review the repeated
gates. Inspect that run's `audit_trace.jsonl` for `artifact_hash_drift` and
`node_invalidated`. An edit at the initial requirements gate happens before
downstream stages run.

Replay uses scenario-specific static templates: greenfield supplies the core
API, brownfield adds batch shortening and buffered analytics, and ambiguous
adds enterprise hardening. Replay does not synthesize code from edits. Existing
tests are protected byte-for-byte; additional tests use separate files. Use a
fresh run directory each time: an existing audit log is not reused.

The ambiguous Java service accepts keys configured through
`shortener.standard-api-key` and `shortener.enterprise-api-key`.
`shortener.require-api-key` defaults to `false`; an invalid supplied key is
always rejected. Supply credentials through approved external configuration,
not source control. Creation and stats requests have process-local token
buckets: enterprise keys get capacity 150 and refill 15 tokens/second;
standard keys and anonymous IPs get capacity 30 and refill 3/second.
Exhaustion returns 429; a full bucket registry returns 503. Redirects and
health bypass rate limiting. The scenario-specific API contract is generated
as `target-service/openapi.yaml`.

Recorded Java artifacts, audit traces and metrics are available at
[`runs/01_greenfield/`](./runs/01_greenfield/),
[`runs/02_brownfield/`](./runs/02_brownfield/) and
[`runs/03_ambiguous_replan/`](./runs/03_ambiguous_replan/). The saved
ambiguous audit records the requirements approval but **no drift event**.

Live mode requires `AGENTIC_LIVE_COMMAND` set to the path of a trusted
executable. The orchestrator invokes it with the stage name as its sole
argument and sends scenario, direct upstream content, feedback, bounded target
context and formatting instructions on stdin. For implementation/testing, it must output complete
file blocks delimited by `@@file relative/path` and `@@end` on separate
lines; other stages return plain text. The executable is not sandboxed. Filtering and redaction are best effort:
inspect the target and use only a trusted, authorized provider. Live output
is not guaranteed correct or semantically adapted to edits.

### Run the Java service

```sh
./mvnw -f target-service/pom.xml spring-boot:run
```

The default H2 database is in memory and is lost when the process exits.
The service accepts `POST /shorten` with `url` and optional `ttlSeconds`,
`POST /shorten/batch` with an `items` array, `GET /{code}`,
`GET /stats/{code}` and `GET /health?analytics=true`. For example:

```sh
curl -i -X POST http://127.0.0.1:8080/shorten \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/","ttlSeconds":3600}'
```

Java accepts HTTPS destinations, rechecks destination addresses on redirect
and optionally blocks domains through `shortener.blocked-domains`. Click
counts are eventually consistent; the bounded queue may drop events. These
commands are separate from the Python commands below.

## Python prerequisites

- Python 3.11 or newer; the application and tests use only the standard
  library. Run all commands below from the repository root.
- `curl` for the optional HTTP examples. Real public DNS resolution is needed
  for those examples; the tests mock destination DNS.
- Replay is offline. Live mode additionally requires a configured network
  API or the Copilot CLI; it may incur external service costs.

## Run the Python tests

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s orchestrator/tests -v
(cd target_service && python3 -m unittest discover -s tests -v)
```

Run the service suite from its directory because its tests import `app`.
The testing node executes `unittest` against the target after implementation;
failures, timeouts, zero discovered tests, and all-skipped suites fail the gate.

## Replay the three Python scenarios

**Use a disposable target.** Replay applies complete replacement files after
the architecture approval, and rollback replaces the *entire* target
directory. Do not run these examples against a live database or an active
service. Back up important data and keep the live SQLite database and WAL
outside the target. Existing test files are protected with SHA-256 baselines;
incompatible fixture replacements fail rather than overwrite those tests.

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
`audit_trace.jsonl`, and `metrics.json`. Use a fresh directory per run: an
existing audit log is never appended to by a new run.

## Python live scenarios

Live mode sends prompts to a provider and can replace target files. It does
not load the fixture. Alongside the requirement and direct upstream artifacts
it supplies bounded target text context, except at release readiness. Context
is sorted, limited to 16 KiB per file and 64 KiB overall, and marked when
truncated. Common secret/configuration files and recognizable secret
assignments are excluded or redacted, but this is not a confidentiality
guarantee. Inspect the target first and use only trusted, authorized providers;
do not send confidential code or secrets to a provider. Results may differ
from replay and are not guaranteed to adapt to edits.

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
baselines. The testing gate executes the target's `unittest` suite.

### Optional fallback and approvals

Fallback is disabled unless explicitly enabled and configured. In Python,
`--allow-fallback --fallback-provider copilot` permits a single fallback
attempt after primary attempts are exhausted or output policy rejects an
attempt; use `api` instead of `copilot` only with the approved API environment.
Integrity failures, human rejection, and unsafe recovery fail closed. Specify
`--approver NAME` and optionally `--approval-note NOTE` to record approval
metadata; otherwise the approver defaults to `$USER`. Approval notes are kept
in the audit log, so do not include sensitive information.

New runs write a hash-chained `audit_trace.jsonl` and `metrics.json` including
`fallback_count`. Historical unchained logs are retained unchanged and are
classified as `legacy_unchained` by the verifier. The chain is unkeyed: without
an external trusted checkpoint it cannot authenticate an approver or detect
complete log replacement or tail truncation.

## Run and exercise the Python service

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
