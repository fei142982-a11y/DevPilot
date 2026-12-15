"""MCP Server 1: Code Search & AST Symbol Inspection (official MCP stdio server)."""

from __future__ import annotations

import ast
import fnmatch
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from app.mcp_servers.sandbox_guard import IGNORED_DIRS, get_sandbox_root, resolve_safe_path

mcp = FastMCP("code_search")


def _iter_files(root: Path, subdir: str = "."):
    base = resolve_safe_path(subdir, root)
    if not base.exists():
        return
    if base.is_file():
        yield base
        return
    for path in sorted(base.rglob("*")):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


@mcp.tool()
def list_workspace_files(subdir: str = ".", pattern: str = "*") -> dict:
    """List files inside the sandbox repository matching a glob pattern."""
    root = get_sandbox_root()
    files: list[dict] = []
    for path in _iter_files(root, subdir):
        rel = path.relative_to(root).as_posix()
        if fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(rel, pattern):
            files.append({"path": rel, "size_bytes": path.stat().st_size})
    return {"root": root.name, "count": len(files), "files": files[:150]}


@mcp.tool()
def search_code(query: str, file_glob: str = "*", max_results: int = 20) -> dict:
    """Search sandbox repository files by literal keyword or regex, returning file paths and line numbers."""
    if not query or not query.strip():
        return {"error": "query cannot be empty", "matches": []}
    root = get_sandbox_root()
    limit = max(1, min(max_results, 50))
    try:
        regex = re.compile(query, re.IGNORECASE)
    except re.error:
        regex = re.compile(re.escape(query), re.IGNORECASE)

    matches: list[dict] = []
    for path in _iter_files(root, "."):
        rel = path.relative_to(root).as_posix()
        if not (fnmatch.fnmatch(path.name, file_glob) or fnmatch.fnmatch(rel, file_glob)):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                matches.append(
                    {
                        "path": rel,
                        "line": lineno,
                        "snippet": line.strip()[:220],
                    }
                )
                if len(matches) >= limit:
                    return {"query": query, "count": len(matches), "truncated": True, "matches": matches}

    return {"query": query, "count": len(matches), "truncated": False, "matches": matches}


@mcp.tool()
def read_file_range(path: str, start_line: int = 1, end_line: int = 120) -> dict:
    """Read a specific line range from a file inside the sandbox repository."""
    root = get_sandbox_root()
    target = resolve_safe_path(path, root)
    if not target.exists() or not target.is_file():
        return {"error": f"File not found: {path}"}
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    s = max(1, start_line)
    e = min(total, max(s, min(end_line, s + 200)))
    numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(s, e + 1)]
    return {
        "path": target.relative_to(root).as_posix(),
        "start_line": s,
        "end_line": e,
        "total_lines": total,
        "content": "\n".join(numbered),
    }


@mcp.tool()
def inspect_symbol(symbol_name: str) -> dict:
    """Inspect Python class/function definitions via AST to get exact file, signature, docstring, and line span."""
    if not symbol_name or not symbol_name.strip():
        return {"error": "symbol_name cannot be empty", "symbols": []}
    root = get_sandbox_root()
    needle = symbol_name.strip().lower()
    found: list[dict] = []

    for path in _iter_files(root, "."):
        if path.suffix != ".py":
            continue
        rel = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel)
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if needle in node.name.lower():
                    args = []
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = [a.arg for a in node.args.args]
                        args += [f"*{a.arg}" for a in node.args.kwonlyargs]
                    found.append(
                        {
                            "name": node.name,
                            "kind": "class" if isinstance(node, ast.ClassDef) else "function",
                            "path": rel,
                            "start_line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno),
                            "args": args,
                            "docstring": (ast.get_docstring(node) or "")[:400],
                        }
                    )
    return {"query": symbol_name, "count": len(found), "symbols": found[:25]}


if __name__ == "__main__":
    mcp.run(transport="stdio")
