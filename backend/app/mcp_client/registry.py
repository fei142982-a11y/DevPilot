"""Official MCP stdio client registry with JSON Schema validation, retry/backoff, and Windows Proactor bridge."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Coroutine, TypeVar

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.core.config import BACKEND_DIR, get_settings

T = TypeVar("T")


@dataclass
class ToolRiskPolicy:
    requires_approval: bool
    risk_level: str  # low | medium | high | critical
    reason: str


TOOL_RISK_POLICIES: dict[str, ToolRiskPolicy] = {
    "write_sandbox_file": ToolRiskPolicy(
        requires_approval=True,
        risk_level="high",
        reason="将创建或覆盖沙箱代码库文件，存在修改源码副作用，需人工审批确认。",
    ),
    "patch_sandbox_file": ToolRiskPolicy(
        requires_approval=True,
        risk_level="high",
        reason="将向沙箱源码写入补丁（Patch），需人工审核目标片段与替换内容。",
    ),
    "run_sandbox_command": ToolRiskPolicy(
        requires_approval=True,
        risk_level="critical",
        reason="将在沙箱环境中执行系统子进程命令，需人工确认命令安全性。",
    ),
}

DEFAULT_SAFE_POLICY = ToolRiskPolicy(
    requires_approval=False,
    risk_level="low",
    reason="只读查询或受控测试工具，默认自动放行。",
)


@dataclass
class MCPToolSpec:
    name: str
    server_name: str
    description: str
    input_schema: dict[str, Any]
    risk_policy: ToolRiskPolicy

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": f"[MCP:{self.server_name}] {self.description}",
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


class _ProactorLoopThread:
    """Dedicated ProactorEventLoop thread on Windows so MCP stdio subprocesses coexist with psycopg SelectorEventLoop."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()

        def _worker() -> None:
            if sys.platform == "win32":
                loop = asyncio.ProactorEventLoop()
            else:
                loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._ready.set()
            loop.run_forever()
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

        self._thread = threading.Thread(target=_worker, name="devpilot-mcp-proactor", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    async def run(self, coro: Coroutine[Any, Any, T]) -> T:
        if self._loop is None:
            self.start()
        assert self._loop is not None
        cfut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return await asyncio.wrap_future(cfut)

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self._loop = None
        self._thread = None


class MCPToolRegistry:
    """Manages live stdio connections to multiple official MCP servers."""

    SERVER_MODULES: dict[str, str] = {
        "code_search": "app.mcp_servers.code_search_server",
        "docs_web": "app.mcp_servers.docs_web_server",
        "sandbox_exec": "app.mcp_servers.sandbox_exec_server",
    }

    def __init__(self, sandbox_root: Path | None = None) -> None:
        self._sandbox_root = sandbox_root
        self._stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._tools: dict[str, MCPToolSpec] = {}
        self._server_status: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._bridge: _ProactorLoopThread | None = None
        self._started = False

    def _use_bridge(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            loop = asyncio.get_running_loop()
            return not isinstance(loop, asyncio.ProactorEventLoop)
        except RuntimeError:
            return True

    async def start(self) -> None:
        async with self._lock:
            if self._started:
                return
            if self._use_bridge():
                self._bridge = _ProactorLoopThread()
                self._bridge.start()
                await self._bridge.run(self._start_inner())
            else:
                await self._start_inner()
            self._started = True

    async def _start_inner(self) -> None:
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        for server_name, module_name in self.SERVER_MODULES.items():
            await self._connect_server(server_name, module_name)

    async def _connect_server(self, server_name: str, module_name: str) -> None:
        assert self._stack is not None
        settings = get_settings()
        sandbox_path = str((self._sandbox_root or settings.resolved_sandbox_path).resolve())
        env = dict(os.environ)
        env["DEVPILOT_SANDBOX_ROOT"] = sandbox_path
        env["PYTHONPATH"] = str(BACKEND_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        env["PYTHONUNBUFFERED"] = "1"

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", module_name],
            env=env,
            cwd=str(BACKEND_DIR),
        )
        try:
            read_stream, write_stream = await self._stack.enter_async_context(stdio_client(params))
            session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            listed = await session.list_tools()

            self._sessions[server_name] = session
            tool_names: list[str] = []
            for t in listed.tools:
                schema = t.inputSchema if isinstance(t.inputSchema, dict) else {"type": "object", "properties": {}}
                policy = TOOL_RISK_POLICIES.get(t.name, DEFAULT_SAFE_POLICY)
                spec = MCPToolSpec(
                    name=t.name,
                    server_name=server_name,
                    description=t.description or "",
                    input_schema=schema,
                    risk_policy=policy,
                )
                self._tools[t.name] = spec
                tool_names.append(t.name)

            self._server_status[server_name] = {
                "server": server_name,
                "module": module_name,
                "transport": "stdio",
                "status": "connected",
                "tool_count": len(tool_names),
                "tools": tool_names,
            }
        except Exception as exc:
            self._server_status[server_name] = {
                "server": server_name,
                "module": module_name,
                "transport": "stdio",
                "status": "error",
                "error": str(exc),
                "tool_count": 0,
                "tools": [],
            }

    async def stop(self) -> None:
        async with self._lock:
            if not self._started:
                return
            if self._bridge is not None:
                try:
                    await self._bridge.run(self._stop_inner())
                except Exception:
                    pass
                self._bridge.stop()
                self._bridge = None
            else:
                await self._stop_inner()
            self._started = False

    async def _stop_inner(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                pass
            self._stack = None
        self._sessions.clear()
        self._tools.clear()

    def list_tools(self) -> list[MCPToolSpec]:
        return list(self._tools.values())

    def get_tool(self, name: str) -> MCPToolSpec | None:
        return self._tools.get(name)

    def openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_tool() for spec in self._tools.values()]

    def server_statuses(self) -> list[dict[str, Any]]:
        return list(self._server_status.values())

    def validate_arguments(self, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str | None]:
        spec = self._tools.get(tool_name)
        if spec is None:
            return False, f"Unknown MCP tool '{tool_name}'. Available: {', '.join(sorted(self._tools.keys()))}"
        if not isinstance(arguments, dict):
            return False, "Tool arguments must be a JSON object."
        try:
            jsonschema.validate(instance=arguments, schema=spec.input_schema)
            return True, None
        except jsonschema.ValidationError as exc:
            return False, f"JSON Schema validation failed for '{tool_name}': {exc.message}"

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        max_retries: int = 2,
        max_output_chars: int | None = None,
    ) -> dict[str, Any]:
        """Validate schema, invoke MCP tool over stdio with exponential backoff, and enforce output cap."""
        started = time.perf_counter()
        valid, err = self.validate_arguments(tool_name, arguments)
        if not valid:
            return {
                "ok": False,
                "tool_name": tool_name,
                "error_type": "schema_validation_error",
                "error": err,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            }

        spec = self._tools[tool_name]
        if spec.server_name not in self._sessions:
            return {
                "ok": False,
                "tool_name": tool_name,
                "server_name": spec.server_name,
                "error_type": "server_disconnected",
                "error": f"MCP server '{spec.server_name}' is not connected.",
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            }

        coro = self._invoke_tool_inner(
            spec,
            arguments,
            started=started,
            max_retries=max_retries,
            max_output_chars=max_output_chars,
        )
        if self._bridge is not None:
            return await self._bridge.run(coro)
        return await coro

    async def _invoke_tool_inner(
        self,
        spec: MCPToolSpec,
        arguments: dict[str, Any],
        *,
        started: float,
        max_retries: int,
        max_output_chars: int | None,
    ) -> dict[str, Any]:
        session = self._sessions[spec.server_name]
        settings = get_settings()
        cap = max_output_chars or settings.tool_output_max_chars
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                result = await asyncio.wait_for(session.call_tool(spec.name, arguments), timeout=30.0)
                parts: list[str] = []
                for item in result.content:
                    text = getattr(item, "text", None)
                    if text is not None:
                        parts.append(text)
                    else:
                        parts.append(str(item))
                raw_text = "\n".join(parts).strip()

                parsed_payload: Any = raw_text
                try:
                    parsed_payload = json.loads(raw_text)
                except Exception:
                    pass

                truncated = False
                display_text = raw_text
                if len(display_text) > cap:
                    display_text = display_text[:cap] + f"\n...[truncated {len(raw_text) - cap} chars]"
                    truncated = True

                is_err = bool(getattr(result, "isError", False))
                return {
                    "ok": not is_err,
                    "tool_name": spec.name,
                    "server_name": spec.server_name,
                    "output": parsed_payload if not truncated else display_text,
                    "output_text": display_text,
                    "truncated": truncated,
                    "attempts": attempt + 1,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                }
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))

        return {
            "ok": False,
            "tool_name": spec.name,
            "server_name": spec.server_name,
            "error_type": "mcp_invocation_error",
            "error": f"Tool '{spec.name}' failed after {max_retries + 1} attempts: {last_exc}",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


mcp_registry = MCPToolRegistry()
