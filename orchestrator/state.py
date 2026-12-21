"""Workflow graph and persistent node state. Requirements: REQ-01, REQ-04, POL-01."""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .telemetry import Telemetry, log_structured


NODE_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "requirements": (),
    "architecture": ("requirements",),
    "implementation": ("architecture",),
    "testing": ("implementation",),
    "documentation": ("architecture",),
    "release_readiness": ("implementation", "testing", "documentation"),
}
PARALLEL_NODES = ("implementation", "testing", "documentation")
NODE_ORDER = tuple(NODE_DEPENDENCIES)


class NodeStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass
class NodeState:
    name: str
    status: NodeStatus = NodeStatus.PENDING
    attempts: int = 0
    output_hash: str | None = None
    first_failure_at: float | None = None
    first_pass: bool = False


@dataclass
class RunState:
    run_dir: Path
    target: Path
    mode: str
    requirement_text: str
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    nodes: dict[str, NodeState] = field(init=False)
    safe_stop: bool = False
    telemetry: Telemetry = field(init=False)

    def __post_init__(self) -> None:
        self.run_dir = self.run_dir.resolve()
        self.target = self.target.absolute()
        if self.run_dir.is_relative_to(self.target.resolve()):
            raise ValueError("run directory must be outside target")
        if (self.run_dir / "audit_trace.jsonl").exists():
            raise FileExistsError("audit log exists; choose a fresh run directory")
        self.nodes = {name: NodeState(name) for name in NODE_ORDER}
        self.telemetry = Telemetry(self.run_dir, self.run_id, self.correlation_id)

    def artifact_path(self, node: str) -> Path:
        suffix = ".json" if node == "implementation" else ".md"
        return self.run_dir / "artifacts" / f"{node}{suffix}"

    def write_artifact(self, node: str, content: str, *, actor: str) -> str:
        path = self.artifact_path(node)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
        digest = self.hash_file(path)
        self.nodes[node].output_hash = digest
        self.telemetry.audit(
            "artifact_written",
            actor=actor,
            node=node,
            artifact_path=str(path),
            output_hash=digest,
        )
        log_structured(
            self.correlation_id,
            "artifact_hashed",
            node=node,
            output_hash=digest,
        )
        return digest

    @staticmethod
    def hash_file(path: Path) -> str:
        hasher = hashlib.sha256()
        with path.open("rb") as artifact:
            for block in iter(lambda: artifact.read(1024 * 1024), b""):
                hasher.update(block)
        return hasher.hexdigest()

    def existing_artifact_hashes(self) -> dict[str, str]:
        return {
            name: self.hash_file(path)
            for name in NODE_ORDER
            if (path := self.artifact_path(name)).is_file()
        }
