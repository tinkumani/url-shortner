"""URL/path policy enforcement and target snapshot recovery. Requirements: REQ-03, POL-02."""

from __future__ import annotations

import ast
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .telemetry import log_structured


class PolicyViolation(RuntimeError):
    """Raised when an artifact or operation violates an enforced policy."""


_URL_PATTERN = re.compile(
    r"(?i)(?:https?://[^\s<>'\"]+|(?:javascript|file|ftp):[^\s<>'\"]*)"
)
_UNSAFE_SCHEME_PATTERN = re.compile(r"(?i)\b(?:javascript|file|ftp)\s*:")


def validate_external_url(url: str) -> None:
    """Require HTTPS and reject private, loopback, and otherwise non-public hosts."""
    try:
        parsed = urlsplit(url.rstrip(".,;:)]}"))
        port = parsed.port
    except ValueError as exc:
        raise PolicyViolation("malformed external URL") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise PolicyViolation("URLs must use HTTPS and include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise PolicyViolation("URLs must not include embedded credentials")
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise PolicyViolation("local hostnames are not allowed")
    try:
        direct_ip = ipaddress.ip_address(hostname)
        addresses = [direct_ip]
    except ValueError:
        try:
            answers = socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
        except (OSError, socket.gaierror) as exc:
            raise PolicyViolation("URL hostname could not be resolved") from exc
        addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    if not addresses or any(not address.is_global for address in addresses):
        raise PolicyViolation("URL host resolves to a non-public IP address")


def validate_output_text(text: str) -> None:
    if _UNSAFE_SCHEME_PATTERN.search(text):
        raise PolicyViolation("unsafe URL scheme in generated artifact")
    for match in _URL_PATTERN.finditer(text):
        if match.group(0).lower().startswith(("javascript:", "file:", "ftp:")):
            raise PolicyViolation("unsafe URL scheme in generated artifact")
        validate_external_url(match.group(0))


def parse_implementation_output(text: str) -> dict[str, str]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PolicyViolation("implementation output must be a JSON object") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("files", {}), dict):
        raise PolicyViolation("implementation output must contain a files object")
    files = parsed.get("files", {})
    if any(not isinstance(path, str) or not isinstance(content, str) for path, content in files.items()):
        raise PolicyViolation("implementation file paths and contents must be strings")
    return files


def _safe_destination(root: Path, relative_path: str) -> Path:
    if "\x00" in relative_path or "\\" in relative_path:
        raise PolicyViolation("invalid implementation file path")
    relative = PurePosixPath(relative_path)
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise PolicyViolation("implementation paths must stay relative to the target")
    if relative.parts[0].endswith(":"):
        raise PolicyViolation("drive-qualified implementation paths are not allowed")
    if root.is_symlink() or not root.is_dir():
        raise PolicyViolation("target root must remain a real directory")
    root = root.resolve(strict=True)
    destination = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise PolicyViolation("implementation path crosses a symlink")
    if destination.exists() and destination.is_symlink():
        raise PolicyViolation("implementation output cannot replace a symlink")
    if not destination.resolve(strict=False).is_relative_to(root):
        raise PolicyViolation("implementation path escapes the target directory")
    return destination


def _is_test_file(path: Path) -> bool:
    in_tests = any(part in {"test", "tests"} for part in path.parts)
    if path.suffix == ".java":
        return in_tests or path.name.endswith("Test.java")
    return path.suffix == ".py" and (
        in_tests or path.name.startswith("test") or path.name.endswith("_test.py")
    )


def _raise_walk_error(error: OSError) -> None:
    raise error


def _test_files(target: Path) -> dict[Path, str]:
    result: dict[Path, str] = {}
    for root, directories, files in os.walk(target, followlinks=False, onerror=_raise_walk_error):
        base = Path(root)
        for name in directories:
            path = base / name
            if path.is_symlink():
                raise PolicyViolation("symlink directory prevents test discovery")
        for name in files:
            path = base / name
            relative = path.relative_to(target)
            if _is_test_file(relative):
                if path.is_symlink() or not path.is_file():
                    raise PolicyViolation("test file must be a regular file")
                result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def capture_test_baseline(target: Path) -> dict[Path, str]:
    try:
        return _test_files(target)
    except OSError as exc:
        raise PolicyViolation("unable to read existing test files") from exc


def verify_test_baseline(target: Path, baseline: dict[Path, str]) -> None:
    current = capture_test_baseline(target)
    for path, digest in baseline.items():
        if current.get(path) != digest:
            raise PolicyViolation(f"existing test file changed or deleted: {path}")


def _validate_new_test(content: str, path: str) -> None:
    if path.endswith(".java"):
        if re.search(r"@\s*(?:(?:org\.junit\.jupiter\.api|org\.junit)\.)?(?:Disabled|Ignore)\b", content):
            raise PolicyViolation(f"disabled or skipped test in {path}")
        return
    try:
        tree = ast.parse(content, filename=path)
    except SyntaxError as exc:
        raise PolicyViolation(f"invalid test source: {path}") from exc
    disabled_names = {"skip", "skipIf", "skipUnless", "skipTest", "expectedFailure", "xfail"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "unittest":
            disabled_names.update(
                alias.asname for alias in node.names
                if alias.name in disabled_names and alias.asname is not None
            )
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Name) and decorator.id in disabled_names:
                    raise PolicyViolation(f"disabled or skipped test in {path}")
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else (
                node.func.id if isinstance(node.func, ast.Name) else ""
            )
            if name in disabled_names:
                raise PolicyViolation(f"disabled or skipped test in {path}")
        if isinstance(node, ast.Attribute) and node.attr in {"skip", "skipif", "expectedFailure", "xfail"}:
            raise PolicyViolation(f"disabled or skipped test in {path}")


def apply_implementation_output(target: Path, text: str) -> None:
    files = parse_implementation_output(text)
    baseline = capture_test_baseline(target)
    destinations: list[tuple[Path, str]] = []
    for relative_path, content in files.items():
        validate_output_text(content)
        destination = _safe_destination(target, relative_path)
        relative = destination.relative_to(target.resolve(strict=True))
        if relative in baseline:
            if hashlib.sha256(content.encode("utf-8")).hexdigest() != baseline[relative]:
                raise PolicyViolation(f"existing test file changed: {relative}")
        elif _is_test_file(relative):
            _validate_new_test(content, relative_path)
        destinations.append((destination, content))
    for destination, content in destinations:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".orchestrator-tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, destination)
    verify_test_baseline(target, baseline)


@dataclass
class TargetSnapshot:
    target: Path
    temporary_root: Path
    backup: Path
    correlation_id: str
    rolled_back: bool = False

    @classmethod
    def create(cls, target: Path, correlation_id: str) -> "TargetSnapshot":
        if not target.exists() or not target.is_dir() or target.is_symlink():
            raise PolicyViolation("target must be an existing, real directory")
        resolved = target.resolve(strict=True)
        temporary_root = Path(
            tempfile.mkdtemp(prefix=".orchestrator-snapshot-", dir=resolved.parent)
        )
        backup = temporary_root / "snapshot"
        try:
            shutil.copytree(resolved, backup, symlinks=True)
        except Exception:
            shutil.rmtree(temporary_root, ignore_errors=True)
            raise
        log_structured(
            correlation_id,
            "target_snapshotted",
            target=str(resolved),
            snapshot=str(backup),
        )
        return cls(resolved, temporary_root, backup, correlation_id)

    def rollback(self) -> None:
        if self.rolled_back:
            return
        if not self.backup.is_dir():
            raise RuntimeError("target snapshot is unavailable")
        restore = self.temporary_root / "restore"
        displaced = self.temporary_root / "displaced"
        shutil.copytree(self.backup, restore, symlinks=True)
        os.replace(self.target, displaced)
        try:
            os.replace(restore, self.target)
        except Exception:
            os.replace(displaced, self.target)
            raise
        shutil.rmtree(displaced)
        self.rolled_back = True
        log_structured(
            self.correlation_id,
            "target_rollback_complete",
            target=str(self.target),
        )

    def cleanup(self) -> None:
        if self.rolled_back or self.backup.exists():
            shutil.rmtree(self.temporary_root)
