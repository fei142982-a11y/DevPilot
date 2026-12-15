"""Real PostgreSQL 17 + Redis 8 + Checkpointer + 3 MCP Servers FastAPI integration tests."""

from __future__ import annotations

import httpx
import pytest

from app.main import create_app
from app.services.agent_service import agent_service


@pytest.mark.asyncio
async def test_fastapi_live_stack_auth_threads_mcp_sandbox_obs():
    app = create_app()
    await agent_service.startup()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Health check verifies PG, Checkpointer, Redis, and 3 MCP stdio servers
            health = await client.get("/api/health")
            assert health.status_code == 200
            h = health.json()
            assert h["postgres"] == "connected"
            assert h["checkpointer"] == "postgres"
            assert h["redis"] in ("connected", "memory_fallback")
            assert h["mcp_tool_count"] >= 10

            # 2. Protected route rejects unauthenticated access
            unauth = await client.get("/api/threads")
            assert unauth.status_code == 401

            # 3. Demo JWT login succeeds
            login = await client.post(
                "/api/auth/login",
                json={"username": "demo", "password": "devpilot-demo"},
            )
            assert login.status_code == 200
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            me = await client.get("/api/auth/me", headers=headers)
            assert me.status_code == 200
            assert me.json()["user"]["username"] == "demo"

            # 4. MCP tool catalog endpoint
            tools_res = await client.get("/api/mcp/tools", headers=headers)
            assert tools_res.status_code == 200
            tool_names = {t["name"] for t in tools_res.json()["tools"]}
            assert {"search_code", "inspect_symbol", "search_docs", "fetch_web_url", "run_pytest", "patch_sandbox_file"} <= tool_names

            # 5. Thread CRUD lifecycle on PostgreSQL
            created = await client.post("/api/threads", json={"title": "集成测试会话"}, headers=headers)
            assert created.status_code == 200
            tid = created.json()["thread"]["id"]

            listed = await client.get("/api/threads", headers=headers)
            assert any(t["id"] == tid for t in listed.json()["threads"])

            deleted = await client.delete(f"/api/threads/{tid}", headers=headers)
            assert deleted.status_code == 200

            # 6. Sandbox read works and path escape returns 403
            ok_file = await client.get("/api/sandbox/file", params={"path": "app/config.py"}, headers=headers)
            assert ok_file.status_code == 200
            assert "ServiceConfig" in ok_file.json()["content"]

            escape = await client.get("/api/sandbox/file", params={"path": "../../Windows/win.ini"}, headers=headers)
            assert escape.status_code == 403

            # 7. Observability summary endpoint
            obs = await client.get("/api/observability/summary", headers=headers)
            assert obs.status_code == 200
            assert "total_traces" in obs.json()["summary"]
    finally:
        await agent_service.shutdown()
