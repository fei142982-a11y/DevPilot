"""Integration tests for the 3 live official MCP stdio servers and security guardrails."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.mcp_client.registry import MCPToolRegistry


@pytest.mark.asyncio
async def test_mcp_servers_live_discovery_and_tools(tmp_path: Path):
    # Copy sandbox_repo to tmp_path so patch/write tests never mutate original demo repo
    sandbox_copy = tmp_path / "sandbox_repo"
    shutil.copytree(get_settings().resolved_sandbox_path, sandbox_copy)

    registry = MCPToolRegistry(sandbox_root=sandbox_copy)
    await registry.start()
    try:
        statuses = {s["server"]: s for s in registry.server_statuses()}
        assert statuses["code_search"]["status"] == "connected"
        assert statuses["docs_web"]["status"] == "connected"
        assert statuses["sandbox_exec"]["status"] == "connected"
        assert len(registry.list_tools()) >= 10

        # 1. Code search & AST symbol inspection
        search_res = await registry.call_tool("search_code", {"query": "ERR_RISK_4004"})
        assert search_res["ok"] is True
        assert search_res["output"]["count"] >= 1
        assert any("risk_engine.py" in m["path"] for m in search_res["output"]["matches"])

        sym_res = await registry.call_tool("inspect_symbol", {"symbol_name": "calculate_order_price"})
        assert sym_res["ok"] is True
        assert sym_res["output"]["count"] >= 1
        assert sym_res["output"]["symbols"][0]["path"] == "app/pricing.py"

        # 2. Docs search
        doc_res = await registry.call_tool("search_docs", {"query": "ERR_SETTLE_5003"})
        assert doc_res["ok"] is True
        assert doc_res["output"]["count"] >= 1

        # 3. Pytest inside sandbox
        pytest_res = await registry.call_tool("run_pytest", {"target": "tests"})
        assert pytest_res["ok"] is True
        assert pytest_res["output"]["passed"] is True

        # 4. JSON Schema strict validation catches bad argument type
        bad_schema = await registry.call_tool("read_file_range", {"path": "app/config.py", "start_line": "not-an-int"})
        assert bad_schema["ok"] is False
        assert bad_schema["error_type"] == "schema_validation_error"

        # 5. Path traversal escape blocked
        escape_res = await registry.call_tool("read_file_range", {"path": "../../Windows/win.ini"})
        assert escape_res["ok"] is False or "escape" in str(escape_res).lower()

        # 6. SSRF private/loopback blocked
        ssrf_res = await registry.call_tool("fetch_web_url", {"url": "http://127.0.0.1:8002/api/health"})
        assert ssrf_res["output"].get("blocked") is True

        ssrf_meta = await registry.call_tool("fetch_web_url", {"url": "http://169.254.169.254/latest/meta-data/"})
        assert ssrf_meta["output"].get("blocked") is True

        # 7. Dangerous shell command blocked
        cmd_res = await registry.call_tool("run_sandbox_command", {"command": "rm -rf /"})
        assert cmd_res["output"].get("blocked") is True

        # 8. Controlled sandbox patch works cleanly on temp copy
        patch_res = await registry.call_tool(
            "patch_sandbox_file",
            {
                "path": "app/risk_engine.py",
                "target_text": "if len(history) >= CONFIG.risk_max_orders_per_window:",
                "replacement_text": "if len(history) > CONFIG.risk_max_orders_per_window:",
            },
        )
        assert patch_res["ok"] is True
        assert patch_res["output"]["applied"] is True
        assert "-        if len(history) >= CONFIG.risk_max_orders_per_window:" in patch_res["output"]["diff"]
    finally:
        await registry.stop()
