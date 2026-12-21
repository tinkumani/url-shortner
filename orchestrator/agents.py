"""Replay and live agent adapters. Requirements: REQ-06, POL-01."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol

from .guardrails import validate_external_url
from .telemetry import log_structured


class Agent(Protocol):
    def generate(
        self,
        node: str,
        *,
        requirement_text: str,
        upstream: dict[str, str],
        error_feedback: str | None,
    ) -> str: ...


class ReplayAgent:
    """Return recorded artifacts without network access or subprocesses."""

    def __init__(self, artifact_file: Path, correlation_id: str) -> None:
        self.correlation_id = correlation_id
        try:
            data = json.loads(artifact_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("replay artifact file is unavailable or invalid") from exc
        if not isinstance(data, dict):
            raise RuntimeError("replay artifact file must contain an object")
        self.artifacts = data

    def generate(
        self,
        node: str,
        *,
        requirement_text: str,
        upstream: dict[str, str],
        error_feedback: str | None,
    ) -> str:
        del requirement_text, upstream, error_feedback
        try:
            output = self.artifacts[node]
        except KeyError as exc:
            raise RuntimeError(f"replay artifact is missing node: {node}") from exc
        if not isinstance(output, str):
            raise RuntimeError(f"replay artifact for {node} must be a string")
        log_structured(
            self.correlation_id,
            "agent_replay_output",
            node=node,
            output_length=len(output),
        )
        return output


class LiveAgent:
    """Call an HTTPS chat-completions API or the Copilot CLI without a shell."""

    def __init__(
        self,
        provider: str,
        correlation_id: str,
        *,
        endpoint: str | None = None,
        model: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        if provider not in {"api", "copilot"}:
            raise ValueError("live provider must be 'api' or 'copilot'")
        self.provider = provider
        self.correlation_id = correlation_id
        self.endpoint = endpoint or os.environ.get("ORCHESTRATOR_LLM_API_URL")
        self.model = model or os.environ.get("ORCHESTRATOR_LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    @staticmethod
    def _prompt(
        node: str,
        requirement_text: str,
        upstream: dict[str, str],
        error_feedback: str | None,
    ) -> str:
        context = json.dumps(
            {key: value for key, value in upstream.items() if key != "__target_context__"},
            sort_keys=True,
        )
        instructions = (
            "Return only a JSON object with a string-to-string 'files' map for "
            "implementation."
            if node == "implementation"
            else "Return the requested stage artifact as plain Markdown."
        )
        feedback = f"\nPrior attempt feedback to address:\n{error_feedback}" if error_feedback else ""
        target = upstream.get("__target_context__")
        return (
            f"Workflow stage: {node}\nRequirement:\n{requirement_text}\n"
            f"Approved upstream artifacts (JSON):\n{context}\n"
            f"{target if target is not None else ''}\n{instructions}{feedback}"
        )

    def generate(
        self,
        node: str,
        *,
        requirement_text: str,
        upstream: dict[str, str],
        error_feedback: str | None,
    ) -> str:
        prompt = self._prompt(node, requirement_text, upstream, error_feedback)
        if self.provider == "api":
            output = self._call_api(prompt)
        else:
            output = self._call_copilot(prompt)
        log_structured(
            self.correlation_id,
            "agent_live_output",
            node=node,
            provider=self.provider,
            output_length=len(output),
        )
        return output

    def _call_api(self, prompt: str) -> str:
        key = os.environ.get("ORCHESTRATOR_LLM_API_KEY")
        if not key:
            raise RuntimeError("ORCHESTRATOR_LLM_API_KEY is required for the API provider")
        if not self.endpoint:
            raise RuntimeError("ORCHESTRATOR_LLM_API_URL is required for the API provider")
        validate_external_url(self.endpoint)
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"LLM API returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError("LLM API request failed") from exc
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("LLM API response did not contain message content") from exc
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("LLM API returned empty content")
        return content

    def _call_copilot(self, prompt: str) -> str:
        executable = shutil.which("copilot")
        if not executable:
            raise RuntimeError("Copilot CLI was not found on PATH")
        try:
            result = subprocess.run(
                [executable, "-p", prompt],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Copilot CLI invocation failed") from exc
        if result.returncode != 0:
            raise RuntimeError(f"Copilot CLI exited with status {result.returncode}")
        if not result.stdout.strip():
            raise RuntimeError("Copilot CLI returned empty output")
        return result.stdout.strip()
