"""Focused orchestration behavior tests. Requirements: REQ-01 through REQ-06, POL-01, POL-02."""

from __future__ import annotations

import json
import io
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from orchestrator.agents import LiveAgent, ReplayAgent
from orchestrator.context import target_context
from orchestrator.engine import HITLReply, Orchestrator
from orchestrator.guardrails import (
    PolicyViolation,
    apply_implementation_output,
    capture_test_baseline,
    validate_external_url,
    verify_test_baseline,
)
from orchestrator.main import build_parser, main
from orchestrator.state import NODE_DEPENDENCIES, PARALLEL_NODES, NodeStatus, RunState
from orchestrator.telemetry import Telemetry


PROJECT_DIR = Path(__file__).resolve().parents[1]
FIXTURE = PROJECT_DIR / "replay_artifacts.json"


class ScriptedHITL:
    def __init__(
        self,
        *,
        decisions: dict[str, list[HITLReply]] | None = None,
        on_respond: Any = None,
    ) -> None:
        self.decisions = decisions or {}
        self.on_respond = on_respond
        self.calls: list[str] = []

    def respond(self, node: str, artifact: Path, current_text: str) -> HITLReply:
        self.calls.append(node)
        if self.on_respond:
            response = self.on_respond(node, artifact, current_text, len(self.calls))
            if response is not None:
                return response
        replies = self.decisions.get(node, [])
        if replies:
            return replies.pop(0)
        return HITLReply("y")


class FakeAgent:
    def __init__(self, outputs: dict[str, str] | None = None, fail: dict[str, int] | None = None):
        self.outputs = outputs or {}
        self.fail = fail or {}
        self.calls: dict[str, int] = {}
        self.feedback: dict[str, list[str | None]] = {}

    def generate(
        self,
        node: str,
        *,
        requirement_text: str,
        upstream: dict[str, str],
        error_feedback: str | None,
    ) -> str:
        self.calls[node] = self.calls.get(node, 0) + 1
        self.feedback.setdefault(node, []).append(error_feedback)
        if self.calls[node] <= self.fail.get(node, 0):
            raise RuntimeError(f"injected {node} failure {self.calls[node]}")
        if node == "implementation":
            return self.outputs.get(node, json.dumps({"files": {}}))
        return self.outputs.get(node, f"# {node}\n")


class OrchestratorTests(unittest.TestCase):
    def test_ambiguous_fixture_marker_and_upstream_drift(self) -> None:
        fixture_path = PROJECT_DIR / "replay_artifacts_ambiguous.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            calls: list[str] = []
            release_count = 0

            def approve(node: str, artifact: Path, text: str, call: int) -> HITLReply:
                nonlocal release_count
                calls.append(node)
                if node == "requirements" and calls.count("requirements") == 1:
                    self.assertIn("[AMBIGUOUS]", text)
                    self.assertFalse((state.target / "app.py").exists())
                if node == "release_readiness":
                    release_count += 1
                    if release_count == 1:
                        requirements = state.artifact_path("requirements")
                        requirements.write_text(
                            requirements.read_text(encoding="utf-8") + "\nHuman clarification.\n",
                            encoding="utf-8",
                        )
                return HITLReply("y")

            with redirect_stderr(io.StringIO()):
                Orchestrator(
                    state, ReplayAgent(fixture_path, state.correlation_id),
                    ScriptedHITL(on_respond=approve),
                ).run()
            self.assertEqual(calls, [
                "requirements", "architecture", "release_readiness",
                "requirements", "architecture", "release_readiness",
            ])
            self.assertEqual(state.nodes["requirements"].attempts, 1)
            for name in ("architecture", *PARALLEL_NODES, "release_readiness"):
                self.assertEqual(state.nodes[name].attempts, 2)
            self.assertIn("Human clarification.", state.artifact_path("requirements").read_text())
            expected = json.loads(fixture["implementation"])["files"]
            for name, content in expected.items():
                self.assertEqual((state.target / name).read_text(encoding="utf-8"), content)
            records = [
                json.loads(line)
                for line in (state.run_dir / "audit_trace.jsonl").read_text().splitlines()
            ]
            self.assertTrue(any(
                record["event"] == "artifact_hash_drift"
                and record.get("node") == "requirements"
                and record.get("old_hash") != record.get("output_hash")
                for record in records
            ))
            invalidated = {
                record["node"] for record in records if record["event"] == "node_invalidated"
            }
            self.assertEqual(invalidated, {"architecture", *PARALLEL_NODES, "release_readiness"})

    def test_fixture_option_alias(self) -> None:
        parser = build_parser()
        self.assertEqual(
            parser.parse_args(["--fixture", "example.json"]).replay_artifacts,
            Path("example.json"),
        )
        self.assertEqual(
            parser.parse_args(["--replay-artifacts", "example.json"]).replay_artifacts,
            Path("example.json"),
        )

    def test_brownfield_replay_applies_only_after_architecture_approval(self) -> None:
        fixture_path = PROJECT_DIR / "replay_artifacts_brownfield.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        expected = json.loads(fixture["implementation"])["files"]
        greenfield = json.loads(FIXTURE.read_text(encoding="utf-8"))
        original_files = json.loads(greenfield["implementation"])["files"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "target_service"
            target.mkdir()
            for name, content in original_files.items():
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
            original_app = (target / "app.py").read_text(encoding="utf-8")
            original_tests = (target / "tests/test_shortener.py").read_bytes()
            state = RunState(
                run_dir=root / "run",
                target=target,
                mode="replay",
                requirement_text="brownfield",
                correlation_id="test-correlation",
                run_id="test-run",
            )

            def approve(node: str, artifact: Path, text: str, call: int) -> HITLReply:
                if node == "architecture":
                    self.assertEqual((target / "app.py").read_text(encoding="utf-8"), original_app)
                return HITLReply("y")

            with redirect_stderr(io.StringIO()):
                Orchestrator(state, ReplayAgent(fixture_path, state.correlation_id), ScriptedHITL(on_respond=approve)).run()
            for name, content in expected.items():
                self.assertEqual((target / name).read_text(encoding="utf-8"), content)
            self.assertEqual((target / "tests/test_shortener.py").read_bytes(), original_tests)

    def test_brownfield_replay_rolls_back_if_current_enterprise_tests_fail(self) -> None:
        fixture_path = PROJECT_DIR / "replay_artifacts_brownfield.json"
        original_target = PROJECT_DIR.parent / "target_service"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = self.make_state(root)
            for name in ("app.py", "README.md", "tests/test_shortener.py"):
                destination = state.target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes((original_target / name).read_bytes())
            original_app = (state.target / "app.py").read_bytes()
            original_tests = (state.target / "tests/test_shortener.py").read_bytes()
            with redirect_stderr(io.StringIO()), self.assertRaisesRegex(
                PolicyViolation, "Target tests failed"
            ):
                Orchestrator(
                    state, ReplayAgent(fixture_path, state.correlation_id), ScriptedHITL()
                ).run()
            self.assertEqual((state.target / "app.py").read_bytes(), original_app)
            self.assertEqual((state.target / "tests/test_shortener.py").read_bytes(), original_tests)
            self.assertFalse((state.target / "tests/test_brownfield.py").exists())

    def make_state(self, root: Path, *, requirement: str = "test requirement") -> RunState:
        target = root / "target_service"
        target.mkdir(parents=True, exist_ok=True)
        return RunState(
            run_dir=root / "run",
            target=target,
            mode="replay",
            requirement_text=requirement,
            correlation_id="test-correlation",
            run_id="test-run",
        )

    def test_graph_barrier_and_offline_replay_are_deterministic(self) -> None:
        self.assertEqual(NODE_DEPENDENCIES["architecture"], ("requirements",))
        self.assertEqual(NODE_DEPENDENCIES["testing"], ("implementation",))
        self.assertEqual(NODE_DEPENDENCIES["release_readiness"], PARALLEL_NODES)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outputs = []
            for index in range(2):
                run_root = root / f"case-{index}"
                run_root.mkdir()
                state = self.make_state(run_root)
                agent = ReplayAgent(FIXTURE, state.correlation_id)
                Orchestrator(state, agent, ScriptedHITL()).run()
                outputs.append(
                    {
                        node: state.artifact_path(node).read_text(encoding="utf-8")
                        for node in NODE_DEPENDENCIES
                    }
                )
                self.assertTrue(
                    all(item.status == NodeStatus.SUCCEEDED for item in state.nodes.values())
                )
                records = [
                    json.loads(line)
                    for line in (state.run_dir / "audit_trace.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines()
                ]
                release_attempt = next(
                    index for index, record in enumerate(records)
                    if record["event"] == "attempt_started"
                    and record.get("node") == "release_readiness"
                )
                barrier = next(
                    index for index, record in enumerate(records)
                    if record["event"] == "parallel_barrier_satisfied"
                )
                self.assertLess(barrier, release_attempt)
                for record in records:
                    self.assertIn("correlation_id", record)
                metrics = json.loads((state.run_dir / "metrics.json").read_text(encoding="utf-8"))
                self.assertEqual(metrics["retry_count"], 0)
                self.assertEqual(metrics["rollback_count"], 0)
                self.assertIsNone(metrics["mttr_seconds"])
            self.assertEqual(outputs[0], outputs[1])

    def test_conditional_requirements_hitl_captures_clarification(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            hitl = ScriptedHITL(
                decisions={
                    "requirements": [
                        HITLReply("edit", "# Clarified requirement\nAnswer: keep existing API behavior."),
                        HITLReply("y"),
                    ]
                }
            )
            Orchestrator(
                state,
                ReplayAgent(FIXTURE, state.correlation_id),
                hitl,
                requirements_ambiguous=True,
            ).run()
            self.assertEqual(
                state.artifact_path("requirements").read_text(encoding="utf-8"),
                "# Clarified requirement\nAnswer: keep existing API behavior.",
            )
            self.assertEqual(hitl.calls.count("requirements"), 2)

    def test_cli_module_help_without_pythonpath(self) -> None:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        result = subprocess.run(
            [sys.executable, "-m", "orchestrator.main", "--help"],
            cwd=PROJECT_DIR.parent,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Run the staged service orchestrator.", result.stdout)

    def test_cli_rejects_unavailable_fallback_provider(self) -> None:
        with (
            patch("orchestrator.main.shutil.which", return_value=None),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            main(["--allow-fallback", "--fallback-provider", "copilot"])
        with (
            patch.dict(os.environ, {"ORCHESTRATOR_LLM_API_URL": "", "ORCHESTRATOR_LLM_API_KEY": ""}),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            main(["--allow-fallback", "--fallback-provider", "api"])

    def test_cli_replay_creates_target_and_writes_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "target_service"
            run_dir = root / "run"
            with (
                patch("builtins.input", side_effect=["y", "y"]),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                result = main(
                    [
                        "--mode",
                        "replay",
                        "--target",
                        str(target),
                        "--run-dir",
                        str(run_dir),
                    ]
                )
            self.assertEqual(result, 0)
            self.assertTrue(target.is_dir())
            self.assertTrue((run_dir / "audit_trace.jsonl").is_file())
            self.assertTrue((run_dir / "metrics.json").is_file())

    def test_human_edit_at_release_replans_only_downstream_nodes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            agent = FakeAgent()
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_baseline.py").write_text(
                "import unittest\nclass Baseline(unittest.TestCase):\n"
                "    def test_existing(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            release_prompts = 0

            def edit_testing(node: str, artifact: Path, text: str, call: int) -> HITLReply | None:
                nonlocal release_prompts
                if node == "release_readiness":
                    release_prompts += 1
                    if release_prompts == 1:
                        testing = state.artifact_path("testing")
                        testing.write_text(text + "\nHuman test note.\n", encoding="utf-8")
                return None

            Orchestrator(
                state,
                agent,
                ScriptedHITL(on_respond=edit_testing),
            ).run()
            self.assertEqual(agent.calls["requirements"], 1)
            self.assertEqual(agent.calls["architecture"], 1)
            for parallel_node in PARALLEL_NODES:
                self.assertEqual(agent.calls[parallel_node], 1)
            self.assertEqual(agent.calls["release_readiness"], 2)
            records = [
                json.loads(line)
                for line in (state.run_dir / "audit_trace.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            invalidated = {
                record["node"]
                for record in records
                if record["event"] == "node_invalidated"
            }
            self.assertEqual(invalidated, {"release_readiness"})

    def test_retry_exhaustion_rolls_back_target_and_safe_stops(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            original = state.target / "existing.txt"
            original.write_text("before\n", encoding="utf-8")
            outputs = {
                "implementation": json.dumps({"files": {"generated.txt": "new output\n"}})
            }
            agent = FakeAgent(outputs, fail={"testing": 4})
            with self.assertRaisesRegex(RuntimeError, "testing failed after 3 retries"):
                Orchestrator(state, agent, ScriptedHITL()).run()
            self.assertEqual(original.read_text(encoding="utf-8"), "before\n")
            self.assertFalse((state.target / "generated.txt").exists())
            self.assertTrue(state.safe_stop)
            self.assertEqual(agent.calls["testing"], 4)
            self.assertTrue(all(agent.feedback["testing"][i] for i in range(1, 4)))
            metrics = json.loads((state.run_dir / "metrics.json").read_text(encoding="utf-8"))
            self.assertEqual(metrics["retry_count"], 3)
            self.assertEqual(metrics["rollback_count"], 1)
            self.assertGreater(metrics["mttr_seconds"], 0)

    def test_policy_failure_rolls_back_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            original = state.target / "existing.txt"
            original.write_text("preserve", encoding="utf-8")
            agent = FakeAgent(
                {"implementation": json.dumps({"files": {"../escape.txt": "unsafe"}})}
            )
            with self.assertRaises(PolicyViolation):
                Orchestrator(state, agent, ScriptedHITL()).run()
            self.assertEqual(agent.calls["implementation"], 1)
            self.assertEqual(original.read_text(encoding="utf-8"), "preserve")
            self.assertFalse((state.target.parent / "escape.txt").exists())
            self.assertTrue(state.safe_stop)
            metrics = json.loads((state.run_dir / "metrics.json").read_text(encoding="utf-8"))
            self.assertEqual(metrics["retry_count"], 0)
            self.assertEqual(metrics["rollback_count"], 1)

    def test_human_rejection_triggers_safe_stop_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            original = state.target / "protected.txt"
            original.write_text("unchanged", encoding="utf-8")
            hitl = ScriptedHITL(
                decisions={"architecture": [HITLReply("n")]}
            )
            with self.assertRaisesRegex(PolicyViolation, "human rejected architecture"):
                Orchestrator(
                    state,
                    ReplayAgent(FIXTURE, state.correlation_id),
                    hitl,
                ).run()
            self.assertEqual(original.read_text(encoding="utf-8"), "unchanged")
            self.assertTrue(state.safe_stop)
            records = [
                json.loads(line)
                for line in (state.run_dir / "audit_trace.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertTrue(
                any(
                    record["event"] == "human_approval"
                    and record.get("approval") == "n"
                    for record in records
                )
            )

    def test_unsafe_urls_are_blocked(self) -> None:
        for value in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://127.0.0.1/private",
            "https://169.254.169.254/latest/meta-data",
            "https://localhost/",
        ):
            with self.subTest(value=value), self.assertRaises(PolicyViolation):
                validate_external_url(value)

    def test_test_files_are_immutable_and_disabled_new_tests_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            tests = target / "tests"
            tests.mkdir()
            existing = tests / "test_existing.py"
            original = "import unittest\nclass Existing(unittest.TestCase):\n    def test_one(self): pass\n"
            existing.write_text(original, encoding="utf-8")
            baseline = capture_test_baseline(target)
            for replacement in ("", "import unittest\n@unittest.skip('no')\nclass Existing: pass\n"):
                with self.subTest(replacement=replacement), self.assertRaises(PolicyViolation):
                    apply_implementation_output(
                        target, json.dumps({"files": {"tests/test_existing.py": replacement}})
                    )
                self.assertEqual(existing.read_text(encoding="utf-8"), original)
            with self.assertRaisesRegex(PolicyViolation, "disabled or skipped"):
                apply_implementation_output(
                    target, json.dumps({"files": {"tests/test_new.py": "@unittest.skip('no')\nclass T: pass\n"}})
                )
            with self.assertRaisesRegex(PolicyViolation, "disabled or skipped"):
                apply_implementation_output(target, json.dumps({"files": {
                    "tests/test_alias.py": "from unittest import skip as ignore\n@ignore('no')\nclass T: pass\n",
                }}))
            existing.unlink()
            with self.assertRaisesRegex(PolicyViolation, "changed or deleted"):
                verify_test_baseline(target, baseline)
            java = target / "src/test/java/ExistingTest.java"
            java.parent.mkdir(parents=True)
            java.write_text("class ExistingTest {}\n", encoding="utf-8")
            java_baseline = capture_test_baseline(target)
            java.write_text("class ExistingTest { void removed() {} }\n", encoding="utf-8")
            with self.assertRaisesRegex(PolicyViolation, "changed or deleted"):
                verify_test_baseline(target, java_baseline)
            with self.assertRaisesRegex(PolicyViolation, "disabled or skipped"):
                apply_implementation_output(target, json.dumps({"files": {
                    "src/test/java/NewTest.java": "@org.junit.Ignore\nclass NewTest {}\n",
                }}))
            (target / "linked-directory").symlink_to(tests, target_is_directory=True)
            with self.assertRaisesRegex(PolicyViolation, "symlink directory"):
                capture_test_baseline(target)

    def test_test_gate_rejects_empty_failed_and_timed_out_suites(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            orchestrator = Orchestrator(state, FakeAgent(), ScriptedHITL())
            with self.assertRaisesRegex(PolicyViolation, "Zero tests discovered"):
                orchestrator._run_target_tests()
            (tests / "test_failure.py").write_text(
                "import unittest\nclass Failure(unittest.TestCase):\n"
                "    def test_failure(self): self.fail('expected failure')\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(PolicyViolation, "expected failure"):
                orchestrator._run_target_tests()
            with patch("orchestrator.engine.subprocess.run", side_effect=subprocess.TimeoutExpired("tests", 120)):
                with self.assertRaisesRegex(PolicyViolation, "timed out"):
                    orchestrator._run_target_tests()
            (tests / "test_failure.py").unlink()
            (tests / "test_skipped.py").write_text(
                "import unittest\nclass Skipped(unittest.TestCase):\n"
                "    @unittest.skip('skip')\n    def test_skip(self): pass\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(PolicyViolation, "Zero tests executed"):
                orchestrator._run_target_tests()

    def test_audit_chain_and_legacy_classification(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            root = Path(temporary)
            telemetry = Telemetry(root, "run", "correlation")
            telemetry.audit("first")
            telemetry.audit("second")
            lines = telemetry.audit_path.read_bytes().splitlines(keepends=True)
            self.assertEqual(json.loads(lines[0])["prev_hash"], "0" * 64)
            self.assertEqual(json.loads(lines[1])["prev_hash"], hashlib.sha256(lines[0]).hexdigest())
            self.assertEqual(Telemetry.verify_audit(telemetry.audit_path), "valid")
            telemetry.audit_path.write_bytes(lines[0].replace(b'"first"', b'"altered"') + lines[1])
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                Telemetry.verify_audit(telemetry.audit_path)
            legacy = root / "legacy.jsonl"
            legacy.write_text('{"event":"old"}\n', encoding="utf-8")
            self.assertEqual(Telemetry.verify_audit(legacy), "legacy_unchained")
            with self.assertRaises(FileExistsError):
                Telemetry(root, "other", "correlation").audit("another")

    def test_target_context_is_bounded_sorted_and_scrubbed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            (target / "a.py").write_text(
                "API_KEY='example-value'\nSERVICE_PASSWORD='example-password'\nprint('safe')\n",
                encoding="utf-8",
            )
            (target / "z.py").write_text("z\n" * 9000, encoding="utf-8")
            (target / ".env").write_text("private", encoding="utf-8")
            (target / "my_secret.py").write_text("private", encoding="utf-8")
            (target / "link.py").symlink_to(target / "a.py")
            for index in range(10):
                (target / f"m{index}.md").write_text("content\n" * 2000, encoding="utf-8")
            result = target_context(target)
            self.assertLessEqual(len(result.encode("utf-8")), 64 * 1024)
            self.assertIn("=== TARGET FILE: a.py ===", result)
            self.assertIn("[REDACTED]", result)
            self.assertNotIn("example-value", result)
            self.assertNotIn("example-password", result)
            self.assertNotIn("my_secret", result)
            self.assertNotIn("link.py", result)
            self.assertIn("[TRUNCATED_CONTEXT_BUDGET]", result)
            self.assertIn("[TRUNCATED: 64KB CONTEXT BUDGET REACHED]", result)
            self.assertEqual(result, target_context(target))

    def test_fallback_recovers_policy_failure_and_records_approver(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            primary = FakeAgent({"implementation": json.dumps({"files": {"../escape": "bad"}})})
            fallback = FakeAgent({"implementation": json.dumps({"files": {"safe.txt": "ok"}})})
            Orchestrator(state, primary, ScriptedHITL(), fallback_agent=fallback,
                         approver_id="reviewer", approval_note="approved").run()
            self.assertEqual(fallback.calls, {"implementation": 1})
            self.assertEqual((state.target / "safe.txt").read_text(), "ok")
            self.assertEqual(state.telemetry.metrics()["fallback_count"], 1)
            records = [json.loads(line) for line in state.telemetry.audit_path.read_text().splitlines()]
            self.assertEqual(sum(event["event"] == "fallback_invoked" for event in records), 1)
            approvals = [event for event in records if event["event"] == "human_approved"]
            self.assertTrue(all(event["approver_id"] == "reviewer" and event["note"] == "approved"
                                for event in approvals))
            self.assertEqual(Telemetry.verify_audit(state.telemetry.audit_path), "valid")

    def test_fallback_after_retries_and_failure_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            existing = state.target / "keep.txt"
            existing.write_text("before", encoding="utf-8")
            primary = FakeAgent(fail={"requirements": 4})
            fallback = FakeAgent(fail={"requirements": 1})
            with self.assertRaisesRegex(RuntimeError, "injected requirements"):
                Orchestrator(state, primary, ScriptedHITL(), fallback_agent=fallback).run()
            self.assertEqual(primary.calls["requirements"], 4)
            self.assertEqual(fallback.calls["requirements"], 1)
            self.assertEqual(existing.read_text(), "before")
            self.assertTrue(state.safe_stop)
            self.assertEqual(state.telemetry.metrics()["fallback_count"], 1)

    def test_fallback_succeeds_after_retry_exhaustion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            primary = FakeAgent(fail={"requirements": 4})
            fallback = FakeAgent()
            Orchestrator(state, primary, ScriptedHITL(), fallback_agent=fallback).run()
            self.assertEqual(primary.calls["requirements"], 4)
            self.assertEqual(fallback.calls, {"requirements": 1})
            self.assertIn("injected requirements", fallback.feedback["requirements"][0])
            self.assertEqual(state.telemetry.metrics()["retry_count"], 3)
            self.assertEqual(state.telemetry.metrics()["fallback_count"], 1)

    def test_fallback_restores_partial_primary_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            class PartialAgent(FakeAgent):
                def generate(self, node: str, **kwargs: Any) -> str:
                    if node == "implementation":
                        (state.target / "unvalidated.txt").write_text("bad", encoding="utf-8")
                    return super().generate(node, **kwargs)
            primary = PartialAgent(fail={"implementation": 4})
            fallback = FakeAgent({"implementation": json.dumps({"files": {"safe.txt": "ok"}})})
            Orchestrator(state, primary, ScriptedHITL(), fallback_agent=fallback).run()
            self.assertFalse((state.target / "unvalidated.txt").exists())
            self.assertEqual((state.target / "safe.txt").read_text(), "ok")

    def test_failed_mandatory_tests_never_invoke_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_failure.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    def test_failure(self): self.fail('expected failure')\n",
                encoding="utf-8",
            )
            fallback = FakeAgent()
            with self.assertRaisesRegex(PolicyViolation, "Target tests failed"):
                Orchestrator(state, FakeAgent(), ScriptedHITL(), fallback_agent=fallback).run()
            self.assertEqual(fallback.calls, {})
            self.assertEqual(state.telemetry.metrics()["fallback_count"], 0)
            self.assertTrue(state.safe_stop)

    def test_integrity_violation_never_invokes_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            existing = tests / "test_ok.py"
            original = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n"
            existing.write_text(original, encoding="utf-8")
            class TamperingAgent(FakeAgent):
                def generate(self, node: str, **kwargs: Any) -> str:
                    if node == "implementation":
                        existing.unlink()
                    return super().generate(node, **kwargs)
            fallback = FakeAgent()
            with self.assertRaisesRegex(PolicyViolation, "changed or deleted|test file must be a regular file"):
                Orchestrator(state, TamperingAgent(), ScriptedHITL(), fallback_agent=fallback).run()
            self.assertEqual(existing.read_text(), original)
            self.assertEqual(fallback.calls, {})
            self.assertEqual(state.telemetry.metrics()["fallback_count"], 0)
            self.assertFalse(list(state.target.parent.glob(".orchestrator-snapshot-*")))

    def test_agent_cannot_add_unvalidated_tests_directly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            existing = tests / "test_ok.py"
            existing.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            class AddingAgent(FakeAgent):
                def generate(self, node: str, **kwargs: Any) -> str:
                    if node == "implementation":
                        (tests / "test_hidden.py").write_text("pass\n", encoding="utf-8")
                    return super().generate(node, **kwargs)
            fallback = FakeAgent()
            with self.assertRaisesRegex(PolicyViolation, "added unexpectedly"):
                Orchestrator(state, AddingAgent(), ScriptedHITL(), fallback_agent=fallback).run()
            self.assertFalse((tests / "test_hidden.py").exists())
            self.assertEqual(fallback.calls, {})

    def test_live_context_reaches_only_requested_stages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, redirect_stderr(io.StringIO()):
            state = self.make_state(Path(temporary))
            state.mode = "live"
            (state.target / "app.py").write_text("print('synthetic')\n", encoding="utf-8")
            tests = state.target / "tests"
            tests.mkdir()
            (tests / "test_ok.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n",
                encoding="utf-8",
            )
            prompts: dict[str, str] = {}
            def provider(prompt: str) -> str:
                node = prompt.split("\n", 1)[0].split(": ", 1)[1]
                prompts[node] = prompt
                return json.dumps({"files": {}}) if node == "implementation" else "# artifact"
            with patch.object(LiveAgent, "_call_copilot", side_effect=provider):
                Orchestrator(state, LiveAgent("copilot", state.correlation_id), ScriptedHITL()).run()
            for node in ("requirements", "architecture", "implementation", "testing", "documentation"):
                self.assertIn("=== TARGET FILE: app.py ===", prompts[node])
            self.assertNotIn("=== TARGET FILE:", prompts["release_readiness"])

    def test_replay_and_live_outputs_share_integrity_gate_and_rollback(self) -> None:
        for mode in ("replay", "live"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                state = self.make_state(Path(temporary))
                state.mode = mode
                tests = state.target / "tests"
                tests.mkdir()
                existing = tests / "test_existing.py"
                original = "import unittest\nclass Existing(unittest.TestCase):\n    def test_one(self): pass\n"
                existing.write_text(original, encoding="utf-8")
                malicious = json.dumps({"files": {"tests/test_existing.py": ""}})
                fixture = Path(temporary) / "fixture.json"
                fixture.write_text(json.dumps({
                    node: malicious if node == "implementation" else f"# {node}\n"
                    for node in NODE_DEPENDENCIES
                }), encoding="utf-8")
                agent = (ReplayAgent(fixture, state.correlation_id) if mode == "replay"
                         else LiveAgent("copilot", state.correlation_id))
                def live_output(prompt: str) -> str:
                    return malicious if "Workflow stage: implementation\n" in prompt else "# artifact\n"
                with (
                    patch.object(LiveAgent, "_call_copilot", side_effect=live_output),
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(PolicyViolation),
                ):
                    Orchestrator(state, agent, ScriptedHITL()).run()
                self.assertEqual(existing.read_text(encoding="utf-8"), original)
                self.assertTrue(state.safe_stop)

    def test_test_runner_deletion_triggers_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            tests = state.target / "tests"
            tests.mkdir()
            existing = tests / "test_existing.py"
            original = "import unittest\nclass Existing(unittest.TestCase):\n    def test_one(self): pass\n"
            existing.write_text(original, encoding="utf-8")
            with (
                patch.object(Orchestrator, "_run_target_tests", side_effect=existing.unlink),
                redirect_stderr(io.StringIO()),
                self.assertRaisesRegex(PolicyViolation, "changed or deleted"),
            ):
                Orchestrator(state, FakeAgent(), ScriptedHITL()).run()
            self.assertEqual(existing.read_text(encoding="utf-8"), original)
            self.assertTrue(state.safe_stop)

    def test_testing_runs_after_implementation_applies_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = self.make_state(Path(temporary))
            source = (
                "import unittest\nfrom pathlib import Path\n"
                "class Check(unittest.TestCase):\n"
                "    def test_generated(self): self.assertEqual(Path('generated.txt').read_text(), 'ready')\n"
            )
            agent = FakeAgent({"implementation": json.dumps({"files": {
                "generated.txt": "ready", "tests/test_generated.py": source,
            }})})
            with redirect_stderr(io.StringIO()):
                Orchestrator(state, agent, ScriptedHITL()).run()
            records = [json.loads(line) for line in (state.run_dir / "audit_trace.jsonl").read_text().splitlines()]
            implementation_done = next(i for i, record in enumerate(records)
                if record["event"] == "node_transition" and record.get("node") == "implementation"
                and record.get("to_status") == "succeeded")
            testing_started = next(i for i, record in enumerate(records)
                if record["event"] == "node_transition" and record.get("node") == "testing"
                and record.get("to_status") == "running")
            self.assertLess(implementation_done, testing_started)


if __name__ == "__main__":
    unittest.main()
