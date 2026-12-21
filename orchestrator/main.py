"""Command-line entry point. Requirements: REQ-02, REQ-06, POL-01."""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

from .agents import LiveAgent, ReplayAgent
from .engine import Orchestrator
from .state import RunState
from .telemetry import Telemetry, log_structured


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the staged service orchestrator.")
    parser.add_argument("--mode", choices=("live", "replay"), default="replay")
    parser.add_argument("--provider", choices=("api", "copilot"), default="api")
    parser.add_argument(
        "--target",
        type=Path,
        default=Path.cwd() / "target_service",
        help="Target directory; created if missing.",
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=Path.cwd() / "orchestrator" / "run",
        help="Directory for node artifacts, audit_trace.jsonl, and metrics.json.",
    )
    parser.add_argument(
        "--replay-artifacts", "--fixture",
        dest="replay_artifacts",
        type=Path,
        default=Path(__file__).with_name("replay_artifacts.json"),
    )
    parser.add_argument(
        "--requirement",
        default="Review and improve the target service, then verify release readiness.",
    )
    parser.add_argument(
        "--requirements-ambiguous",
        action="store_true",
        help="Pause for human clarification of an ambiguous requirement.",
    )
    parser.add_argument("--api-endpoint", help="HTTPS chat-completions endpoint for live API mode.")
    parser.add_argument("--model", help="Model name for live API mode.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_id = str(uuid.uuid4())
    correlation_id = str(uuid.uuid4())
    args.target = args.target.absolute()
    args.target.mkdir(parents=True, exist_ok=True)
    state: RunState | None = None
    fallback_telemetry = Telemetry(args.run_dir, run_id, correlation_id)
    try:
        state = RunState(
            run_dir=args.run_dir,
            target=args.target,
            mode=args.mode,
            requirement_text=args.requirement,
            correlation_id=correlation_id,
            run_id=run_id,
        )
        if args.mode == "replay":
            agent = ReplayAgent(args.replay_artifacts, correlation_id)
        else:
            agent = LiveAgent(
                args.provider,
                correlation_id,
                endpoint=args.api_endpoint,
                model=args.model,
            )
        orchestrator = Orchestrator(
            state,
            agent,
            requirements_ambiguous=(
                args.requirements_ambiguous or "[AMBIGUOUS]" in args.requirement
            ),
        )
        orchestrator.run()
        print(f"Run complete. Artifacts and telemetry: {state.run_dir}")
        return 0
    except Exception as exc:
        log_structured(
            correlation_id,
            "run_failed",
            error_type=type(exc).__name__,
        )
        print(f"Run failed safely: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        (state.telemetry if state is not None else fallback_telemetry).write_metrics()


if __name__ == "__main__":
    raise SystemExit(main())
