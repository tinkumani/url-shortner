"""Dependency scheduler, gates, retries, HITL, and replanning. Requirements: REQ-01 through REQ-05."""

from __future__ import annotations

import subprocess
import sys
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .agents import Agent, LiveAgent
from .context import target_context
from .guardrails import (
    PolicyViolation,
    TargetSnapshot,
    apply_implementation_output,
    capture_test_baseline,
    parse_implementation_output,
    validate_output_text,
    verify_test_baseline,
)
from .state import (
    NODE_DEPENDENCIES,
    NODE_ORDER,
    PARALLEL_NODES,
    NodeStatus,
    RunState,
)


@dataclass(frozen=True)
class HITLReply:
    decision: str
    edited_text: str | None = None


class HITLProvider(Protocol):
    def respond(self, node: str, artifact: Path, current_text: str) -> HITLReply: ...


class ConsoleHITL:
    """Interactive `y`/`n`/`edit` approval, with dot-terminated multiline edits."""

    def respond(self, node: str, artifact: Path, current_text: str) -> HITLReply:
        del current_text
        print(f"\nHuman approval required for {node}: {artifact}")
        while True:
            decision = input("Approve? [y/n/edit] ").strip().lower()
            if decision in {"y", "n"}:
                return HITLReply(decision)
            if decision == "edit":
                print("Enter replacement artifact text; finish with a line containing only '.'.")
                lines: list[str] = []
                while True:
                    line = input()
                    if line == ".":
                        break
                    lines.append(line)
                return HITLReply("edit", "\n".join(lines) + "\n")
            print("Enter y, n, or edit.")


class _IntegrityViolation(PolicyViolation):
    """Protected tests or the target filesystem are no longer trustworthy."""


class _MandatoryTestFailure(PolicyViolation):
    """The target test gate failed and cannot be bypassed by fallback."""


@dataclass(frozen=True)
class NodeSpec:
    name: str
    dependencies: tuple[str, ...]

    def entry_gate(self, state: RunState) -> None:
        if state.safe_stop:
            raise PolicyViolation("run is in safe-stop")
        incomplete = [
            dependency
            for dependency in self.dependencies
            if state.nodes[dependency].status != NodeStatus.SUCCEEDED
        ]
        if incomplete:
            raise PolicyViolation(
                f"{self.name} entry gate blocked by dependencies: {', '.join(incomplete)}"
            )

    def exit_gate(self, output: str) -> None:
        if not output.strip():
            raise PolicyViolation(f"{self.name} output cannot be empty")
        validate_output_text(output)
        if self.name == "implementation":
            parse_implementation_output(output)


class Orchestrator:
    """Execute the fixed DAG and recover the target on any terminal failure."""

    max_retries = 3

    def __init__(
        self,
        state: RunState,
        agent: Agent,
        hitl: HITLProvider | None = None,
        *,
        requirements_ambiguous: bool = False,
        fallback_agent: Agent | None = None,
        approver_id: str | None = None,
        approval_note: str | None = None,
    ) -> None:
        self.state = state
        self.agent = agent
        self.hitl = hitl or ConsoleHITL()
        self.requirements_ambiguous = requirements_ambiguous
        self.fallback_agent = fallback_agent
        self.approver_id = approver_id or os.environ.get("USER", "")
        self.approval_note = approval_note
        self._target_lock = threading.RLock()
        self.specs = {
            name: NodeSpec(name, dependencies)
            for name, dependencies in NODE_DEPENDENCIES.items()
        }
        self._approved_hashes: dict[str, str] = {}
        self._test_baseline: dict[Path, str] = {}
        self._expected_tests: dict[Path, str] = {}

    def run(self) -> None:
        snapshot: TargetSnapshot | None = None
        restored = False
        completed = False
        try:
            snapshot = TargetSnapshot.create(
                self.state.target, self.state.correlation_id
            )
            self._test_baseline = capture_test_baseline(self.state.target)
            self._expected_tests = dict(self._test_baseline)
            self.state.telemetry.audit(
                "run_started",
                actor="orchestrator",
                mode=self.state.mode,
                target=str(self.state.target),
            )
            self._schedule()
            self._verify_integrity()
            completed = True
            self.state.telemetry.audit("run_succeeded", actor="orchestrator")
        except Exception as exc:
            self.state.safe_stop = True
            safe_stop_started = time.monotonic()
            self.state.telemetry.audit(
                "safe_stop",
                actor="orchestrator",
                error_type=type(exc).__name__,
            )
            if snapshot is not None:
                self.state.telemetry.rollback()
                self.state.telemetry.audit("rollback_started", actor="orchestrator")
                try:
                    snapshot.rollback()
                    restored = True
                    self.state.telemetry.audit("rollback_succeeded", actor="orchestrator")
                    recovered_at = time.monotonic()
                    failure_times = [
                        node.first_failure_at
                        for node in self.state.nodes.values()
                        if node.first_failure_at is not None
                    ]
                    if failure_times:
                        for failure_time in failure_times:
                            self.state.telemetry.recovery(recovered_at - failure_time)
                    else:
                        self.state.telemetry.recovery(recovered_at - safe_stop_started)
                except Exception as rollback_error:
                    self.state.telemetry.audit(
                        "rollback_failed",
                        actor="orchestrator",
                        error_type=type(rollback_error).__name__,
                    )
                    raise RuntimeError("safe-stop rollback failed") from rollback_error
            raise
        finally:
            if snapshot is not None and (completed or restored):
                snapshot.cleanup()
            self.state.telemetry.write_metrics()

    def _schedule(self) -> None:
        while True:
            if all(
                self.state.nodes[name].status == NodeStatus.SUCCEEDED
                for name in NODE_ORDER
            ):
                return

            requirements = self.state.nodes["requirements"]
            if requirements.status != NodeStatus.SUCCEEDED:
                self._execute_node("requirements")
            if "[AMBIGUOUS]" in self.state.artifact_path("requirements").read_text(encoding="utf-8"):
                self.requirements_ambiguous = True
            if self.requirements_ambiguous and self._approved_hashes.get("requirements") != requirements.output_hash:
                self._human_approval("requirements")

            architecture = self.state.nodes["architecture"]
            if architecture.status != NodeStatus.SUCCEEDED:
                self._execute_node("architecture")
                self._human_approval("architecture")

            pending_parallel = [
                node
                for node in PARALLEL_NODES
                if self.state.nodes[node].status != NodeStatus.SUCCEEDED
                and all(self.state.nodes[dependency].status == NodeStatus.SUCCEEDED
                        for dependency in NODE_DEPENDENCIES[node])
            ]
            if pending_parallel:
                self._execute_parallel(pending_parallel)
                continue

            if all(
                self.state.nodes[node].status == NodeStatus.SUCCEEDED
                for node in PARALLEL_NODES
            ):
                release = self.state.nodes["release_readiness"]
                if release.status != NodeStatus.SUCCEEDED:
                    self._execute_node("release_readiness")
                    self._human_approval("release_readiness")

            if all(
                self.state.nodes[name].status == NodeStatus.SUCCEEDED
                for name in NODE_ORDER
            ):
                return

    def _execute_parallel(self, nodes: list[str]) -> None:
        self.state.telemetry.audit(
            "parallel_barrier_entered",
            actor="orchestrator",
            nodes=nodes,
        )
        errors: list[Exception] = []
        with ThreadPoolExecutor(max_workers=len(nodes), thread_name_prefix="orchestrator") as pool:
            futures = {pool.submit(self._execute_node, node): node for node in nodes}
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise errors[0]
        self.state.telemetry.audit(
            "parallel_barrier_satisfied",
            actor="orchestrator",
            nodes=nodes,
        )

    def _execute_node(self, node: str) -> None:
        node_state = self.state.nodes[node]
        spec = self.specs[node]
        try:
            spec.entry_gate(self.state)
        except PolicyViolation:
            self.state.telemetry.audit(
                "entry_gate_failed",
                actor="orchestrator",
                node=node,
                status=node_state.status.value,
            )
            self._mark_failed(node, "entry gate rejected execution")
            raise
        self.state.telemetry.audit(
            "node_transition",
            actor="orchestrator",
            node=node,
            from_status=node_state.status.value,
            to_status=NodeStatus.RUNNING.value,
        )
        node_state.status = NodeStatus.RUNNING
        self.state.telemetry.node_started()
        feedback: str | None = None

        primary_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            node_state.attempts += 1
            self.state.telemetry.audit(
                "attempt_started",
                actor="orchestrator",
                node=node,
                attempt=attempt,
                max_retries=self.max_retries,
            )
            started = time.monotonic()
            try:
                digest = self._attempt_node(node, spec, self.agent, feedback)
                self._complete_node(node, attempt, digest)
                return
            except _IntegrityViolation:
                self._mark_failed(node, "test integrity rejected execution")
                raise
            except _MandatoryTestFailure:
                self._mark_failed(node, "mandatory target tests failed")
                raise
            except PolicyViolation as exc:
                if node_state.first_failure_at is None:
                    node_state.first_failure_at = time.monotonic()
                primary_error = exc
                feedback = f"{type(exc).__name__}: {exc}"
                self.state.telemetry.audit(
                    "attempt_failed", actor="ai", node=node, attempt=attempt,
                    error_type=type(exc).__name__,
                )
                break
            except Exception as exc:
                if node_state.first_failure_at is None:
                    node_state.first_failure_at = started
                feedback = f"{type(exc).__name__}: {exc}"
                primary_error = exc
                self.state.telemetry.audit(
                    "attempt_failed",
                    actor="ai",
                    node=node,
                    attempt=attempt,
                    error_type=type(exc).__name__,
                )
                if attempt > self.max_retries:
                    break
                self.state.telemetry.retry()
                self.state.telemetry.audit(
                    "retry_scheduled",
                    actor="orchestrator",
                    node=node,
                    attempt=attempt + 1,
                    feedback_injected=True,
                )

        if self.fallback_agent is not None:
            self._verify_integrity()
            self.state.telemetry.fallback()
            self.state.telemetry.audit("fallback_invoked", actor="orchestrator", node=node)
            node_state.attempts += 1
            try:
                digest = self._attempt_node(node, spec, self.fallback_agent, feedback)
                self._complete_node(node, node_state.attempts, digest)
                return
            except Exception:
                self._mark_failed(node, "fallback failed")
                raise
        self._mark_failed(node, "exit policy rejected output" if isinstance(primary_error, PolicyViolation)
                          else "retry ceiling exhausted")
        if isinstance(primary_error, PolicyViolation):
            raise primary_error
        raise RuntimeError(f"{node} failed after {self.max_retries} retries") from primary_error

    def _verify_integrity(self) -> None:
        try:
            with self._target_lock:
                verify_test_baseline(self.state.target, self._test_baseline)
                if capture_test_baseline(self.state.target) != self._expected_tests:
                    raise PolicyViolation("test files changed, were deleted, or were added unexpectedly")
        except PolicyViolation as exc:
            raise _IntegrityViolation(str(exc)) from exc

    def _attempt_node(self, node: str, spec: NodeSpec, agent: Agent, feedback: str | None) -> str:
        checkpoint: TargetSnapshot | None = None
        safe_to_cleanup = False
        expected_before: dict[Path, str] = {}
        try:
            self._verify_integrity()
            if self.fallback_agent is not None and node in {"implementation", "testing"}:
                with self._target_lock:
                    expected_before = dict(self._expected_tests)
                    checkpoint = TargetSnapshot.create(self.state.target, self.state.correlation_id)
            upstream = self._upstream_artifacts(node)
            if isinstance(agent, LiveAgent) and node != "release_readiness":
                with self._target_lock:
                    upstream["__target_context__"] = target_context(self.state.target)
            started = time.monotonic()
            try:
                output = agent.generate(
                    node, requirement_text=self.state.requirement_text,
                    upstream=upstream, error_feedback=feedback,
                )
            finally:
                self.state.telemetry.add_ai_latency(time.monotonic() - started)
            self._verify_integrity()
            spec.exit_gate(output)
            if node == "implementation":
                with self._target_lock:
                    apply_implementation_output(self.state.target, output)
                    self._expected_tests = capture_test_baseline(self.state.target)
            if node == "testing":
                try:
                    self._run_target_tests()
                finally:
                    self._verify_integrity()
            self._verify_integrity()
            digest = self.state.write_artifact(node, output, actor="ai")
            safe_to_cleanup = True
            return digest
        except _IntegrityViolation:
            safe_to_cleanup = True
            raise
        except Exception:
            try:
                self._verify_integrity()
            except _IntegrityViolation:
                safe_to_cleanup = True
                raise
            if checkpoint is not None:
                with self._target_lock:
                    checkpoint.rollback()
                    self._expected_tests = expected_before
            safe_to_cleanup = True
            raise
        finally:
            if checkpoint is not None and safe_to_cleanup:
                checkpoint.cleanup()

    def _complete_node(self, node: str, attempt: int, digest: str) -> None:
        node_state = self.state.nodes[node]
        node_state.output_hash = digest
        node_state.status = NodeStatus.SUCCEEDED
        node_state.first_pass = attempt == 1
        self.state.telemetry.node_succeeded(attempt)
        self.state.telemetry.audit(
            "node_transition", actor="orchestrator", node=node,
            from_status=NodeStatus.RUNNING.value, to_status=NodeStatus.SUCCEEDED.value,
            attempt=attempt, output_hash=digest,
        )
        if node_state.first_failure_at is not None:
            self.state.telemetry.recovery(time.monotonic() - node_state.first_failure_at)
            node_state.first_failure_at = None

    def _run_target_tests(self) -> None:
        if not (self.state.target / "tests").is_dir():
            raise _MandatoryTestFailure("Quality Gate Violation: Zero tests discovered in target directory")
        runner = (
            "import sys, unittest; "
            "suite = unittest.defaultTestLoader.discover('tests'); "
            "result = unittest.TextTestRunner(verbosity=2).run(suite); "
            "sys.exit(5 if result.testsRun == 0 else "
            "(6 if len(result.skipped) >= result.testsRun else "
            "(0 if result.wasSuccessful() else 1)))"
        )
        try:
            result = subprocess.run(
                [sys.executable, "-c", runner],
                cwd=self.state.target,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise _MandatoryTestFailure("Quality Gate Violation: Target tests timed out") from exc
        except OSError as exc:
            raise _MandatoryTestFailure("Quality Gate Violation: Unable to execute target tests") from exc
        if result.returncode == 5:
            raise _MandatoryTestFailure("Quality Gate Violation: Zero tests discovered in target directory")
        if result.returncode == 6:
            raise _MandatoryTestFailure("Quality Gate Violation: Zero tests executed; all tests were skipped")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise _MandatoryTestFailure(f"Quality Gate Violation: Target tests failed:\n{detail}")

    def _upstream_artifacts(self, node: str) -> dict[str, str]:
        upstream: dict[str, str] = {}
        for dependency in NODE_DEPENDENCIES[node]:
            path = self.state.artifact_path(dependency)
            if path.is_file():
                upstream[dependency] = path.read_text(encoding="utf-8")
        return upstream

    def _human_approval(self, node: str) -> set[str]:
        before = self.state.existing_artifact_hashes()
        artifact = self.state.artifact_path(node)
        decision = ""
        while decision != "y":
            interaction_started = time.monotonic()
            current_text = artifact.read_text(encoding="utf-8")
            reply = self.hitl.respond(node, artifact, current_text)
            elapsed = time.monotonic() - interaction_started
            self.state.telemetry.add_human_latency(elapsed)
            decision = reply.decision.strip().lower()
            self.state.telemetry.audit(
                "human_approval",
                actor="human",
                node=node,
                approval=decision,
            )
            if decision == "n":
                self._mark_failed(node, "human rejected approval")
                raise PolicyViolation(f"human rejected {node}")
            if decision == "edit":
                if reply.edited_text is None:
                    self._mark_failed(node, "human edit had no replacement text")
                    raise PolicyViolation("edit decision did not include replacement text")
                try:
                    self.specs[node].exit_gate(reply.edited_text)
                except PolicyViolation:
                    self._mark_failed(node, "human-edited artifact failed exit gate")
                    raise
                digest = self.state.write_artifact(
                    node, reply.edited_text, actor="human"
                )
                self.state.nodes[node].output_hash = digest
                continue
            if decision != "y":
                self._mark_failed(node, "invalid human approval response")
                raise PolicyViolation("human approval must be y, n, or edit")
            final_text = artifact.read_text(encoding="utf-8")
            try:
                self.specs[node].exit_gate(final_text)
            except PolicyViolation:
                self._mark_failed(node, "approved artifact failed exit gate")
                raise
            if node == "implementation":
                apply_implementation_output(self.state.target, final_text)
            if not self.approver_id.strip():
                self._mark_failed(node, "approver identity is missing")
                raise PolicyViolation("approver identity is required")
            fields = {"approver_id": self.approver_id}
            if self.approval_note is not None:
                fields["note"] = self.approval_note
            self.state.telemetry.audit(
                "human_approved", actor="human", node=node, **fields
            )

        after = self.state.existing_artifact_hashes()
        changed = {
            name
            for name in set(before) | set(after)
            if before.get(name) != after.get(name)
        }
        invalidated: set[str] = set()
        for changed_node in changed:
            new_hash = after.get(changed_node)
            self.state.nodes[changed_node].output_hash = new_hash
            self.state.telemetry.audit(
                "artifact_hash_drift",
                actor="human",
                node=changed_node,
                old_hash=before.get(changed_node),
                output_hash=new_hash,
            )
            dependents = self._downstream_closure(changed_node)
            if changed_node == node:
                dependents.discard(node)
            invalidated.update(dependents)
        for dependent in invalidated:
            old_status = self.state.nodes[dependent].status
            self.state.nodes[dependent].status = NodeStatus.PENDING
            self.state.nodes[dependent].first_pass = False
            self.state.telemetry.audit(
                "node_invalidated",
                actor="orchestrator",
                node=dependent,
                from_status=old_status.value,
                to_status=NodeStatus.PENDING.value,
                cause=sorted(changed),
            )
        current_hash = self.state.hash_file(artifact)
        self._approved_hashes[node] = current_hash
        self.state.telemetry.audit(
            "human_approval_complete",
            actor="human",
            node=node,
            approval="y",
            output_hash=current_hash,
        )
        return invalidated

    def _mark_failed(self, node: str, reason: str) -> None:
        node_state = self.state.nodes[node]
        previous = node_state.status
        if previous == NodeStatus.FAILED:
            return
        node_state.status = NodeStatus.FAILED
        self.state.telemetry.audit(
            "node_transition",
            actor="orchestrator",
            node=node,
            from_status=previous.value,
            to_status=NodeStatus.FAILED.value,
            reason=reason,
        )

    @staticmethod
    def _downstream_closure(node: str) -> set[str]:
        downstream: set[str] = set()
        changed = True
        while changed:
            changed = False
            for candidate, dependencies in NODE_DEPENDENCIES.items():
                if candidate not in downstream and (
                    node in dependencies or any(dep in downstream for dep in dependencies)
                ):
                    downstream.add(candidate)
                    changed = True
        return downstream
