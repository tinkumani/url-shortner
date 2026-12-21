"""Bounded, filtered target context for live agents."""

from __future__ import annotations

import os
import re
from pathlib import Path


_EXTENSIONS = {".java", ".py", ".xml", ".yml", ".yaml", ".properties", ".md", ".json"}
_EXCLUDED_DIRS = {
    ".git", "target", "__pycache__", ".venv", "venv", "node_modules",
    "build", "dist", ".pytest_cache", ".mypy_cache",
}
_SECRET = re.compile(
    r"(?im)([\"']?\b[A-Z0-9_]*(?:SECRET_KEY|API_KEY|PASSWORD)\b[\"']?\s*[:=]\s*)([^\r\n,}]+)"
)
_FILE_LIMIT = 16 * 1024
_CONTEXT_LIMIT = 64 * 1024
_TOTAL_MARKERS = "[TRUNCATED_CONTEXT_BUDGET]\n[TRUNCATED: 64KB CONTEXT BUDGET REACHED]\n"


def _excluded(name: str) -> bool:
    lowered = name.lower()
    return (
        lowered in _EXCLUDED_DIRS
        or lowered.startswith(".env")
        or "secret" in lowered
        or "credential" in lowered
        or lowered.endswith((".key", ".pem", ".sqlite3"))
    )


def _raise_walk_error(error: OSError) -> None:
    raise error


def target_context(target: Path) -> str:
    paths: list[Path] = []
    for root, dirs, files in os.walk(target, followlinks=False, onerror=_raise_walk_error):
        base = Path(root)
        dirs[:] = [name for name in dirs if not _excluded(name) and not (base / name).is_symlink()]
        for name in files:
            path = base / name
            if not _excluded(name) and path.suffix.lower() in _EXTENSIONS and not path.is_symlink():
                paths.append(path)
    paths.sort(key=lambda path: path.relative_to(target).as_posix())
    sections: list[str] = []
    content_bytes = 0
    truncated = False
    # Reserve room for the manifest and both total-budget markers.
    remaining = _CONTEXT_LIMIT - 128 - len(_TOTAL_MARKERS.encode("utf-8"))
    for path in paths:
        with path.open("rb") as source:
            raw = source.read(_FILE_LIMIT + 1)
        too_large = len(raw) > _FILE_LIMIT
        raw = raw[:_FILE_LIMIT]
        if b"\x00" in raw:
            continue
        try:
            text = raw.decode("utf-8", errors="ignore" if too_large else "strict")
        except UnicodeDecodeError:
            continue
        if too_large:
            # Do not expose a partial final line that could contain a credential.
            text = text.rsplit("\n", 1)[0] if "\n" in text else ""
        text = _SECRET.sub(r"\1[REDACTED]", text)
        data_size = len(text.encode("utf-8"))
        suffix = "\n[TRUNCATED: 16KB FILE LIMIT]\n" if too_large else "\n"
        section = f"=== TARGET FILE: {path.relative_to(target).as_posix()} ===\n{text}{suffix}=== END FILE ===\n"
        size = len(section.encode("utf-8"))
        if size > remaining:
            truncated = True
            break
        sections.append(section)
        remaining -= size
        content_bytes += data_size
    manifest = f"TARGET CONTEXT: {len(sections)} files, {content_bytes} bytes\n"
    result = manifest + "".join(sections) + (_TOTAL_MARKERS if truncated else "")
    if len(result.encode("utf-8")) > _CONTEXT_LIMIT:
        raise RuntimeError("target context exceeds budget")
    return result
