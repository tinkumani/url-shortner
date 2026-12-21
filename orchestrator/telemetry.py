"""Structured logging, audit records, and run metrics. Requirements: REQ-05, POL-01."""

from __future__ import annotations

import json
import hashlib
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_structured(correlation_id: str, event: str, **fields: Any) -> None:
    """Write one correlation-aware JSON log record to stderr."""
    record = {
        "timestamp": _timestamp(),
        "correlation_id": correlation_id,
        "event": event,
        **fields,
    }
    print(json.dumps(record, sort_keys=True, default=str), file=sys.stderr, flush=True)


class Telemetry:
    """Thread-safe audit writer and metrics collector for one orchestrator run."""

    def __init__(self, run_dir: Path, run_id: str, correlation_id: str) -> None:
        self.run_dir = run_dir
        self.run_id = run_id
        self.correlation_id = correlation_id
        self.audit_path = run_dir / "audit_trace.jsonl"
        self.metrics_path = run_dir / "metrics.json"
        self._lock = threading.Lock()
        self._nodes_started = 0
        self._first_pass_successes = 0
        self._retries = 0
        self._rollbacks = 0
        self._fallbacks = 0
        self._recoveries: list[float] = []
        self._ai_latency = 0.0
        self._human_latency = 0.0
        self._previous_hash = "0" * 64
        self._audit_started = False
        run_dir.mkdir(parents=True, exist_ok=True)

    def audit(
        self,
        event: str,
        *,
        actor: str = "orchestrator",
        node: str | None = None,
        **fields: Any,
    ) -> None:
        record = {
            "timestamp": _timestamp(),
            "correlation_id": self.correlation_id,
            "run_id": self.run_id,
            "event": event,
            "actor": actor,
        }
        if node is not None:
            record["node"] = node
        record.update(fields)
        with self._lock:
            record["prev_hash"] = self._previous_hash
            line = (json.dumps(record, sort_keys=True, default=str) + "\n").encode("utf-8")
            with self.audit_path.open("r+b" if self._audit_started else "xb") as audit_file:
                audit_file.seek(0, 2)
                audit_file.write(line)
            self._audit_started = True
            self._previous_hash = hashlib.sha256(line).hexdigest()
        log_structured(self.correlation_id, event, run_id=self.run_id, actor=actor, **{
            key: value for key, value in fields.items() if key not in {"content", "prompt", "note"}
        })

    @staticmethod
    def verify_audit(path: Path) -> str:
        previous = "0" * 64
        legacy = False
        chained = False
        with path.open("rb") as audit_file:
            for line in audit_file:
                if not line.endswith(b"\n"):
                    raise ValueError("incomplete audit line")
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ValueError("invalid audit record") from exc
                if not isinstance(record, dict):
                    raise ValueError("invalid audit record")
                if "prev_hash" not in record:
                    legacy = True
                else:
                    chained = True
                    if record["prev_hash"] != previous:
                        raise ValueError("audit hash mismatch")
                if legacy and chained:
                    raise ValueError("mixed chained and legacy audit records")
                previous = hashlib.sha256(line).hexdigest()
        if not (legacy or chained):
            raise ValueError("empty audit log")
        return "legacy_unchained" if legacy else "valid"

    def node_started(self) -> None:
        with self._lock:
            self._nodes_started += 1

    def node_succeeded(self, attempt: int) -> None:
        if attempt == 1:
            with self._lock:
                self._first_pass_successes += 1

    def retry(self) -> None:
        with self._lock:
            self._retries += 1

    def rollback(self) -> None:
        with self._lock:
            self._rollbacks += 1

    def fallback(self) -> None:
        with self._lock:
            self._fallbacks += 1

    def recovery(self, seconds: float) -> None:
        with self._lock:
            self._recoveries.append(max(0.0, seconds))

    def add_ai_latency(self, seconds: float) -> None:
        with self._lock:
            self._ai_latency += max(0.0, seconds)

    def add_human_latency(self, seconds: float) -> None:
        with self._lock:
            self._human_latency += max(0.0, seconds)

    def metrics(self) -> dict[str, Any]:
        with self._lock:
            fpy = (
                self._first_pass_successes / self._nodes_started
                if self._nodes_started
                else 0.0
            )
            mttr = (
                sum(self._recoveries) / len(self._recoveries)
                if self._recoveries
                else None
            )
            return {
                "first_pass_yield": fpy,
                "nodes_started": self._nodes_started,
                "first_pass_successes": self._first_pass_successes,
                "retry_count": self._retries,
                "rollback_count": self._rollbacks,
                "fallback_count": self._fallbacks,
                "mttr_seconds": mttr,
                "ai_latency_seconds": self._ai_latency,
                "human_latency_seconds": self._human_latency,
            }

    def write_metrics(self) -> None:
        payload = {
            "run_id": self.run_id,
            "correlation_id": self.correlation_id,
            **self.metrics(),
        }
        temporary = self.metrics_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(self.metrics_path)
        log_structured(
            self.correlation_id,
            "metrics_written",
            run_id=self.run_id,
            path=str(self.metrics_path),
        )
