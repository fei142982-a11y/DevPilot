"""Deterministic end-to-end LangGraph tests: HITL interrupt/resume (approve & reject) + loop circuit-breaker."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.core.config import get_settings
from app.graph import builder as builder_mod
from app.graph.llm_client import LLMCallResult
from app.graph.state import RunExecutionContext, current_run_context
from app.mcp_client.registry import MCPToolRegistry


class _ScriptedLLM:
    def __init__(self, responses: list[LLMCallResult], final_text: str = "已完成核验与处理。") -> None:
        self._responses = list(responses)
        self._final_text = final_text

    async def chat(self, messages, *, tools=None, json_mode=False, temperature=None, max_tokens=1200):
        if self._responses:
            return self._responses.pop(0)
        if json_mode:
            return LLMCallResult('{"verdict":"pass","feedback":"ok"}', [], 40, 20, 12.0, "mock")
        return LLMCallResult("Ready for synthesis.", [], 40, 15, 10.0, "mock")

    async def stream_chat(self, messages, *, temperature=None, max_tokens=1600):
        yield {"type": "token", "text": self._final_text}
        yield {
            "type": "done",
            "full_text": self._final_text,
            "prompt_tokens": 50,
            "completion_tokens": 25,
            "latency_ms": 15.0,
        }


@pytest.mark.asyncio
async def test_langgraph_hitl_approve_and_reject(monkeypatch, tmp_path: Path):
    sandbox_copy = tmp_path / "sandbox_repo"
    shutil.copytree(get_settings().resolved_sandbox_path, sandbox_copy)

    registry = MCPToolRegistry(sandbox_root=sandbox_copy)
    await registry.start()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(ev_type: str, data: dict[str, Any]) -> None:
        events.append((ev_type, data))

    try:
        # ---- Case 1: High-risk write_sandbox_file pauses at HITL interrupt, then APPROVED ----
        scripted_approve = _ScriptedLLM(
            [
                # Planner
                LLMCallResult(
                    '{"goal":"创建测试说明文件","needs_tools":true,"complexity":"simple","steps":[{"id":1,"title":"写入文件","tool_hint":"write_sandbox_file"}]}',
                    [],
                    50,
                    30,
                    10.0,
                    "mock",
                ),
                # Executor step 1 -> calls sensitive write_sandbox_file
                LLMCallResult(
                    "准备写入新文件",
                    [
                        {
                            "id": "call_1",
                            "name": "write_sandbox_file",
                            "arguments": {"path": "docs/hitl_note.md", "content": "# HITL Verified\n"},
                        }
                    ],
                    60,
                    25,
                    10.0,
                    "mock",
                ),
                # Executor step 2 -> finishes after write
                LLMCallResult("文件已成功写入", [], 50, 15, 10.0, "mock"),
                # Critic -> pass
                LLMCallResult('{"verdict":"pass","feedback":"已确认写入"}', [], 40, 15, 10.0, "mock"),
            ],
            final_text="已批准并成功写入 `docs/hitl_note.md`。",
        )
        monkeypatch.setattr(builder_mod, "llm_client", scripted_approve)

        graph = builder_mod.build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
        ctx = RunExecutionContext(emit=emit, enable_hitl=True, enable_compression=True)
        tok = current_run_context.set(ctx)
        cfg = {"configurable": {"thread_id": "th_hitl_approve"}}
        try:
            paused = await graph.ainvoke(
                {
                    "thread_id": "th_hitl_approve",
                    "run_id": "run_1",
                    "user_id": "u1",
                    "user_query": "帮我新建 docs/hitl_note.md",
                    "chat_history": [],
                },
                config=cfg,
            )
            assert "__interrupt__" in paused
            assert not (sandbox_copy / "docs/hitl_note.md").exists()

            resumed = await graph.ainvoke(
                Command(resume={"approved": True, "comment": "确认放行"}),
                config=cfg,
            )
            assert "__interrupt__" not in resumed
            assert (sandbox_copy / "docs/hitl_note.md").exists()
            assert "HITL Verified" in (sandbox_copy / "docs/hitl_note.md").read_text(encoding="utf-8")
        finally:
            current_run_context.reset(tok)

        # ---- Case 2: High-risk write pauses, then REJECTED -> no file created ----
        scripted_reject = _ScriptedLLM(
            [
                LLMCallResult(
                    '{"goal":"写入被拒测试","needs_tools":true,"complexity":"simple","steps":[{"id":1,"title":"写入","tool_hint":"write_sandbox_file"}]}',
                    [],
                    50,
                    30,
                    10.0,
                    "mock",
                ),
                LLMCallResult(
                    "准备写入",
                    [
                        {
                            "id": "call_2",
                            "name": "write_sandbox_file",
                            "arguments": {"path": "docs/should_not_exist.md", "content": "nope"},
                        }
                    ],
                    60,
                    25,
                    10.0,
                    "mock",
                ),
                LLMCallResult("用户已拒绝写入，改为仅输出建议", [], 50, 15, 10.0, "mock"),
                LLMCallResult('{"verdict":"pass","feedback":"遵守拒绝"}', [], 40, 15, 10.0, "mock"),
            ],
            final_text="已遵守拒绝审批决定，未修改任何文件。",
        )
        monkeypatch.setattr(builder_mod, "llm_client", scripted_reject)
        graph2 = builder_mod.build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
        tok2 = current_run_context.set(ctx)
        cfg2 = {"configurable": {"thread_id": "th_hitl_reject"}}
        try:
            paused2 = await graph2.ainvoke(
                {
                    "thread_id": "th_hitl_reject",
                    "run_id": "run_2",
                    "user_id": "u1",
                    "user_query": "新建 docs/should_not_exist.md",
                    "chat_history": [],
                },
                config=cfg2,
            )
            assert "__interrupt__" in paused2
            resumed2 = await graph2.ainvoke(
                Command(resume={"approved": False, "comment": "禁止写盘"}),
                config=cfg2,
            )
            assert not (sandbox_copy / "docs/should_not_exist.md").exists()
            assert "未修改" in resumed2["final_answer"]
        finally:
            current_run_context.reset(tok2)
    finally:
        await registry.stop()


@pytest.mark.asyncio
async def test_langgraph_loop_circuit_breaker(monkeypatch, tmp_path: Path):
    sandbox_copy = tmp_path / "sandbox_repo"
    shutil.copytree(get_settings().resolved_sandbox_path, sandbox_copy)

    registry = MCPToolRegistry(sandbox_root=sandbox_copy)
    await registry.start()
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(ev_type: str, data: dict[str, Any]) -> None:
        events.append((ev_type, data))

    try:
        dup_call = [{"id": "c_dup", "name": "search_code", "arguments": {"query": "ERR_RISK_4004"}}]
        scripted_loop = _ScriptedLLM(
            [
                LLMCallResult(
                    '{"goal":"测试死循环熔断","needs_tools":true,"complexity":"simple","steps":[{"id":1,"title":"检索","tool_hint":"search_code"}]}',
                    [],
                    40,
                    25,
                    10.0,
                    "mock",
                ),
                # Step 1 calls search_code
                LLMCallResult("第一次检索", dup_call, 40, 20, 10.0, "mock"),
                # Step 2 mistakenly repeats the exact same call -> circuit breaker MUST fire!
                LLMCallResult("重复检索", dup_call, 40, 20, 10.0, "mock"),
            ],
            final_text="熔断器已终止重复调用并汇总已有证据。",
        )
        monkeypatch.setattr(builder_mod, "llm_client", scripted_loop)
        graph = builder_mod.build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
        ctx = RunExecutionContext(emit=emit, enable_hitl=True, enable_compression=True)
        tok = current_run_context.set(ctx)
        try:
            res = await graph.ainvoke(
                {
                    "thread_id": "th_loop_test",
                    "run_id": "run_loop",
                    "user_id": "u1",
                    "user_query": "查找 ERR_RISK_4004",
                    "chat_history": [],
                },
                config={"configurable": {"thread_id": "th_loop_test"}},
            )
            assert res["loop_detected"] is True
            assert res["terminated_reason"] == "loop_breaker_triggered"
            assert any(ev == "guardrail_triggered" and d.get("kind") == "loop_circuit_breaker" for ev, d in events)
        finally:
            current_run_context.reset(tok)
    finally:
        await registry.stop()
