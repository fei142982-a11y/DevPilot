"""MCP Server 3: Controlled Sandbox Execution, Pytest & Patch Tools (official MCP stdio server)."""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys

from mcp.server.fastmcp import FastMCP

from app.mcp_servers.sandbox_guard import get_sandbox_root, resolve_safe_path

mcp = FastMCP("sandbox_exec")

# Secondary defense-in-depth blacklist inside MCP server (even after HITL approval)
_FORBIDDEN_CMD_PATTERNS = [
    re.compile(r"\b(rm\s+-rf|del\s+/s|rmdir\s+/s|format\s+|shutdown|reboot)\b", re.IGNORECASE),
    re.compile(r"\b(curl|wget|invoke-webrequest|iwr|nc|ncat)\b", re.IGNORECASE),
    re.compile(r"(>>?|\|\s*(sh|bash|cmd|powershell|pwsh))", re.IGNORECASE),
    re.compile(r"(\.\./|\.\.\\|/etc/|c:\\windows)", re.IGNORECASE),
]

_ALLOWED_CMD_PREFIXES = (
    "python",
    "pytest",
    "git status",
    "git diff",
    "git log",
)


@mcp.tool()
def run_pytest(target: str = "tests") -> dict:
    """Run pytest inside the sandbox repository and return exit code plus compact summary."""
    root = get_sandbox_root()
    target_path = resolve_safe_path(target, root)
    if not target_path.exists():
        return {"error": f"Test target not found: {target}", "returncode": 2}
    rel_target = target_path.relative_to(root).as_posix()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith("PYTEST_")
    }
    env["PYTHONPATH"] = str(root)
    cmd = [sys.executable, "-m", "pytest", rel_target, "-q", "--tb=short"]
    if (root / "pytest.ini").exists():
        cmd.extend(["-c", str(root / "pytest.ini")])
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=25,
        )
        return {
            "target": rel_target,
            "returncode": proc.returncode,
            "passed": proc.returncode == 0,
            "stdout": proc.stdout[-2500:],
            "stderr": proc.stderr[-1000:],
        }
    except subprocess.TimeoutExpired:
        return {"target": rel_target, "returncode": 124, "passed": False, "error": "pytest timed out after 25s"}


@mcp.tool()
def write_sandbox_file(path: str, content: str) -> dict:
    """Create or overwrite a file inside the sandbox repository (high-risk write tool requiring HITL approval)."""
    root = get_sandbox_root()
    target = resolve_safe_path(path, root)
    existed = target.exists()
    old_lines = target.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True) if existed else []
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    new_lines = content.splitlines(keepends=True)
    diff_text = "".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=2,
        )
    )
    return {
        "path": target.relative_to(root).as_posix(),
        "action": "updated" if existed else "created",
        "bytes_written": len(content.encode("utf-8")),
        "diff": diff_text[:2000],
    }


@mcp.tool()
def patch_sandbox_file(path: str, target_text: str, replacement_text: str) -> dict:
    """Replace an exact snippet in a sandbox file and return unified diff (high-risk write tool requiring HITL approval)."""
    root = get_sandbox_root()
    target = resolve_safe_path(path, root)
    if not target.exists() or not target.is_file():
        return {"error": f"File not found: {path}", "applied": False}
    original = target.read_text(encoding="utf-8")
    count = original.count(target_text)
    if count == 0:
        return {"error": "target_text not found in file", "applied": False}
    if count > 1:
        return {"error": f"target_text matched {count} times; provide more surrounding lines", "applied": False}

    updated = original.replace(target_text, replacement_text, 1)
    target.write_text(updated, encoding="utf-8")
    diff_text = "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=2,
        )
    )
    return {
        "path": target.relative_to(root).as_posix(),
        "applied": True,
        "diff": diff_text[:2000],
    }


@mcp.tool()
def run_sandbox_command(command: str) -> dict:
    """Run an allowlisted diagnostic command inside sandbox_repo (high-risk command requiring HITL approval)."""
    cmd = (command or "").strip()
    if not cmd:
        return {"blocked": True, "error": "Command cannot be empty"}
    for pattern in _FORBIDDEN_CMD_PATTERNS:
        if pattern.search(cmd):
            return {"blocked": True, "error": f"Command blocked by sandbox security policy: {cmd}"}

    lowered = cmd.lower()
    if not any(lowered.startswith(prefix) for prefix in _ALLOWED_CMD_PREFIXES):
        return {
            "blocked": True,
            "error": f"Command prefix not in allowlist ({', '.join(_ALLOWED_CMD_PREFIXES)}): {cmd}",
        }

    root = get_sandbox_root()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            shell=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return {
            "command": cmd,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-2000:],
            "stderr": proc.stderr[-1000:],
        }
    except subprocess.TimeoutExpired:
        return {"command": cmd, "returncode": 124, "error": "Command timed out after 20s"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
