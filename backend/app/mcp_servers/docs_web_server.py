"""MCP Server 2: Technical Docs Search & SSRF-Safe Web Fetch (official MCP stdio server)."""

from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx
from mcp.server.fastmcp import FastMCP

from app.mcp_servers.sandbox_guard import get_sandbox_root, resolve_safe_path

mcp = FastMCP("docs_web")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            cleaned = data.strip()
            if cleaned:
                self.parts.append(cleaned)


def _split_markdown_sections(path_rel: str, text: str) -> list[dict]:
    sections: list[dict] = []
    heading = "Overview"
    buf: list[str] = []
    for line in text.splitlines():
        if line.startswith("#"):
            if buf:
                sections.append({"path": path_rel, "heading": heading, "content": "\n".join(buf).strip()})
                buf = []
            heading = line.lstrip("#").strip()
        else:
            buf.append(line)
    if buf:
        sections.append({"path": path_rel, "heading": heading, "content": "\n".join(buf).strip()})
    return sections


def _tokenize(text: str) -> list[str]:
    ascii_tokens = re.findall(r"[a-zA-Z0-9_]+", text.lower())
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", text)
    cjk_bigrams = [cjk_chars[i] + cjk_chars[i + 1] for i in range(len(cjk_chars) - 1)]
    return ascii_tokens + cjk_bigrams + cjk_chars


@mcp.tool()
def search_docs(query: str, max_results: int = 5) -> dict:
    """Search repository Markdown docs (API spec, Runbook SOPs, Changelog, README) by section."""
    if not query or not query.strip():
        return {"error": "query cannot be empty", "results": []}
    root = get_sandbox_root()
    doc_files = []
    readme = root / "README.md"
    if readme.exists():
        doc_files.append(readme)
    docs_dir = root / "docs"
    if docs_dir.exists():
        doc_files.extend(sorted(docs_dir.rglob("*.md")))

    q_lower = query.lower().strip()
    q_tokens = set(_tokenize(query))
    scored: list[tuple[float, dict]] = []

    for doc_path in doc_files:
        rel = doc_path.relative_to(root).as_posix()
        text = doc_path.read_text(encoding="utf-8", errors="replace")
        for sec in _split_markdown_sections(rel, text):
            combined = f"{sec['heading']}\n{sec['content']}"
            comb_lower = combined.lower()
            score = 0.0
            if q_lower in comb_lower:
                score += 10.0
            sec_tokens = set(_tokenize(combined))
            overlap = len(q_tokens & sec_tokens)
            score += overlap * 1.2
            if any(tok in sec["heading"].lower() for tok in q_tokens if len(tok) >= 2):
                score += 2.5
            if score > 0:
                scored.append((round(score, 2), sec))

    scored.sort(key=lambda item: item[0], reverse=True)
    limit = max(1, min(max_results, 10))
    results = [
        {
            "score": sc,
            "path": sec["path"],
            "heading": sec["heading"],
            "excerpt": sec["content"][:900],
        }
        for sc, sec in scored[:limit]
    ]
    return {"query": query, "count": len(results), "results": results}


@mcp.tool()
def read_doc_file(path: str) -> dict:
    """Read a complete Markdown documentation file inside the sandbox docs directory."""
    root = get_sandbox_root()
    target = resolve_safe_path(path, root)
    if not target.exists() or not target.is_file():
        return {"error": f"Document not found: {path}"}
    if target.suffix.lower() not in {".md", ".txt"}:
        return {"error": "read_doc_file only supports .md and .txt files"}
    return {
        "path": target.relative_to(root).as_posix(),
        "content": target.read_text(encoding="utf-8", errors="replace")[:5000],
    }


def _check_ssrf(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise PermissionError(f"Unsupported URL scheme: {parsed.scheme}")
    host = parsed.hostname
    if not host:
        raise PermissionError("Missing hostname in URL")
    lowered = host.lower()
    if lowered in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "metadata.google.internal"}:
        raise PermissionError(f"SSRF blocked: private/loopback host '{host}' is forbidden.")
    try:
        ip = ipaddress.ip_address(lowered)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise PermissionError(f"SSRF blocked: non-public IP '{host}' is forbidden.")
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
            for info in infos:
                resolved_ip = ipaddress.ip_address(info[4][0])
                if (
                    resolved_ip.is_private
                    or resolved_ip.is_loopback
                    or resolved_ip.is_link_local
                    or resolved_ip.is_reserved
                ):
                    raise PermissionError(
                        f"SSRF blocked: host '{host}' resolves to non-public IP {resolved_ip}."
                    )
        except PermissionError:
            raise
        except Exception:
            pass


@mcp.tool()
def fetch_web_url(url: str, max_chars: int = 2200) -> dict:
    """Fetch a public HTTP/HTTPS web page with SSRF protection and extract readable text."""
    try:
        _check_ssrf(url)
    except PermissionError as exc:
        return {"blocked": True, "error": str(exc)}

    limit = max(300, min(max_chars, 4000))
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            resp = client.get(url, headers={"User-Agent": "DevPilot-MCP-DocsFetcher/1.0"})
            if resp.is_redirect:
                location = resp.headers.get("location", "")
                return {
                    "status_code": resp.status_code,
                    "redirect_blocked": True,
                    "location": location,
                    "note": "Redirects are disabled for SSRF safety; fetch target URL explicitly if public.",
                }
            ctype = resp.headers.get("content-type", "")
            body = resp.text
            if "html" in ctype.lower():
                parser = _TextExtractor()
                parser.feed(body)
                extracted = " ".join(parser.parts)
            else:
                extracted = body
            return {
                "url": url,
                "status_code": resp.status_code,
                "content_type": ctype,
                "content": extracted[:limit],
            }
    except Exception as exc:
        return {"url": url, "error": f"Fetch failed: {exc}"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
