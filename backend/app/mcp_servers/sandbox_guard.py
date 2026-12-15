"""Shared sandbox path confinement and security guardrails for MCP servers."""

from __future__ import annotations

import os
from pathlib import Path

IGNORED_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", ".next"}


def get_sandbox_root() -> Path:
    raw = os.environ.get("DEVPILOT_SANDBOX_ROOT")
    if raw:
        return Path(raw).resolve()
    return (Path(__file__).resolve().parents[3] / "sandbox_repo").resolve()


def resolve_safe_path(relative_or_path: str, root: Path | None = None) -> Path:
    base = (root or get_sandbox_root()).resolve()
    cleaned = (relative_or_path or ".").strip().replace("\\", "/")
    if cleaned.startswith("/"):
        cleaned = cleaned.lstrip("/")
    candidate = (base / cleaned).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise PermissionError(
            f"Path escape blocked: '{relative_or_path}' resolves outside sandbox root."
        ) from exc
    return candidate
