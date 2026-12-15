"""Additional edge-case & resilience tests: live Redis Lua rate limiter, Critic retry, JWT errors, and Tracer."""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path

import jwt
import pytest
from fastapi import HTTPException
from langgraph.checkpoint.memory import MemorySaver

from app.core.config import get_settings
from app.core.db import db_pool
from app.core.redis_client import RedisRuntime
from app.core.security import decode_access_token
from app.graph import builder as builder_mod
from app.graph.llm_client import LLMCallResult, extract_json_object
from app.graph.state import RunExecutionContext, current_run_context
from app.mcp_client.registry import MCPToolRegistry
from app.observability.tracker import TraceRecorder, estimate_cost_usd


def test_jwt_rejects_tampered_and_expired_tokens():
    settings = get_settings()
    expired = jwt.encode(
        {"sub": "u1", "username": "u1", "role": "engineer", "exp": int(time.time()) - 10},
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(HTTPException) as exc1:
        decode_access_token(expired)
    assert exc1.value.status_code == 401

    with pytest.raises(HTTPException) as exc2:
        decode_access_token("not.a.valid.jwt")
    assert exc2.value.status_code == 401


def test_extract_json_object_handles_fences_and_noise():
    raw = 'Here is the plan:\n```json\n{"goal": "fix bug", "needs_tools": true}\n```\nThanks!'
    obj = extract_json_object(raw)
    assert obj["goal"] == "fix bug"
    assert obj["needs_tools"] is True
    assert extract_json_object("completely invalid text") == {}


def test_cost_estimation_precision():
    cost = estimate_cost_usd("deepseek-chat", 100_000, 10_000)
    # 0.1 * 0.27 + 0.01 * 1.10 = 0.027 + 0.011 = 0.038
    assert cost == pytest.approx(0.038, abs=1e-6)


@pytest.mark.asyncio
async def test_live_redis_lua_token_bucket_and_sse_replay():
    rt = RedisRuntime()
    connected = await rt.connect()
    assert connected is True
    try:
        key = f"live_rl_{uuid.uuid4().hex[:8]}"
        allowed = 0
        blocked = 0
        for _ in range(25):
            r = await rt.check_rate_limit(key, cost=1.0)
            assert r.backend == "redis"
            if r.allowed:
                allowed += 1
            else:
                blocked += 1
        assert allowed == 20
        assert blocked == 5

        run_id = f"run_live_{uuid.uuid4().hex[:8]}"
        await rt.push_sse_event(run_id, 1, {"type": "run_started", "data": {}})
        await rt.push_sse_event(run_id, 2, {"type": "plan_created", "data": {"n": 1}})
        await rt.push_sse_event(run_id, 3, {"type": "run_completed", "data": {}})
        replayed = await rt.read_sse_events_after(run_id, 1)
        assert [eid for eid, _ in replayed] == [2, 3]
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_trace_recorder_persists_to_postgres():
    await db_pool.open()
    trace_id = f"tr_test_{uuid.uuid4().hex[:10]}"
    tracer = TraceRecorder(
        trace_id=trace_id,
        thread_id="th_obs_unit",
        run_id="run_obs_unit",
        user_id="usr_obs_unit",
        name="unit_trace_test",
        input_text="unit test input",
        model="deepseek-chat",
    )
    await tracer.start()
    tracer.mark_ttft()
    await tracer.record_span(
        name="planner",
        span_type="llm",
        prompt_tokens=120,
        completion_tokens=45,
        latency_ms=112.5,
    )
    summary = await tracer.finish(status="completed", output_text="done")
    assert summary["total_tokens"] == 165
    assert summary["ttft_ms"] is not None

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT total_tokens, status FROM obs_traces WHERE id = %s", (trace_id,))
            row = await cur.fetchone()
            assert row is not None
            assert row["total_tokens"] == 165
            assert row["status"] == "completed"
            await cur.execute("DELETE FROM obs_traces WHERE id = %s", (trace_id,))


@pytest.mark.asyncio
async def test_critic_retry_triggers_second_evidence_pass(monkeypatch, tmp_path: Path):
    sandbox_copy = tmp_path / "sandbox_repo"
    shutil.copytree(get_settings().resolved_sandbox_path, sandbox_copy)
    registry = MCPToolRegistry(sandbox_root=sandbox_copy)
    await registry.start()
    events: list[tuple[str, dict]] = []

    async def emit(ev_type: str, data: dict) -> None:
        events.append((ev_type, data))

    class _CriticRetryLLM:
        def __init__(self) -> None:
            self._queue = [
                # Planner
                LLMCallResult('{"goal":"查错并核对源码","needs_tools":true,"complexity":"medium","steps":[{"id":1,"title":"搜代码","tool_hint":"search_code"}]}', [], 30, 20, 5.0, "mock"),
                # Executor 1 -> search_code
                LLMCallResult("先搜索错误码", [{"id": "c1", "name": "search_code", "arguments": {"query": "ERR_RISK_4004"}}], 40, 20, 5.0, "mock"),
                # Executor 2 -> prematurely says ready
                LLMCallResult("找到文件了", [], 40, 15, 5.0, "mock"),
                # Critic 1 -> RETRY! asks to read risk_engine.py lines
                LLMCallResult('{"verdict":"retry","feedback":"请读取 app/risk_engine.py 具体行号确认边界条件"}', [], 40, 20, 5.0, "mock"),
                # Executor 3 -> follows critic feedback and reads file
                LLMCallResult("补读 risk_engine.py", [{"id": "c2", "name": "read_file_range", "arguments": {"path": "app/risk_engine.py", "start_line": 70, "end_line": 100}}], 50, 20, 5.0, "mock"),
                # Executor 4 -> ready
                LLMCallResult("已核实边界条件", [], 50, 15, 5.0, "mock"),
                # Critic 2 -> PASS
                LLMCallResult('{"verdict":"pass","feedback":"证据完备"}', [], 40, 15, 5.0, "mock"),
            ]

        async def chat(self, messages, *, tools=None, json_mode=False, temperature=None, max_tokens=1200):
            return self._queue.pop(0)

        async def stream_chat(self, messages, *, temperature=None, max_tokens=1600):
            yield {"type": "token", "text": "已通过 Critic 补查核实边界缺陷。"}
            yield {"type": "done", "full_text": "已通过 Critic 补查核实边界缺陷。", "prompt_tokens": 30, "completion_tokens": 15, "latency_ms": 5.0}

    try:
        monkeypatch.setattr(builder_mod, "llm_client", _CriticRetryLLM())
        graph = builder_mod.build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
        ctx = RunExecutionContext(emit=emit, enable_hitl=True, enable_compression=True, max_critic_retries=2)
        tok = current_run_context.set(ctx)
        try:
            res = await graph.ainvoke(
                {
                    "thread_id": "th_critic_retry",
                    "run_id": "run_critic_retry",
                    "user_id": "u1",
                    "user_query": "排查 ERR_RISK_4004 边界条件",
                    "chat_history": [],
                },
                config={"configurable": {"thread_id": "th_critic_retry"}},
            )
            assert res["critic_retries"] == 1
            assert res["critic_verdict"] == "pass"
            tool_events = [d["tool_name"] for ev, d in events if ev == "tool_start"]
            assert tool_events == ["search_code", "read_file_range"]
        finally:
            current_run_context.reset(tok)
    finally:
        await registry.stop()


@pytest.mark.asyncio
async def test_fast_path_skips_tools_for_greeting(monkeypatch):
    class _FastPathLLM:
        async def chat(self, messages, *, tools=None, json_mode=False, temperature=None, max_tokens=1200):
            return LLMCallResult('{"goal":"回应问候","needs_tools":false,"complexity":"simple","steps":[{"id":1,"title":"直接回复","tool_hint":"none"}]}', [], 20, 15, 4.0, "mock")

        async def stream_chat(self, messages, *, temperature=None, max_tokens=1600):
            yield {"type": "token", "text": "你好，我是 DevPilot。"}
            yield {"type": "done", "full_text": "你好，我是 DevPilot。", "prompt_tokens": 20, "completion_tokens": 10, "latency_ms": 4.0}

    monkeypatch.setattr(builder_mod, "llm_client", _FastPathLLM())
    registry = MCPToolRegistry()
    graph = builder_mod.build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
    events: list[str] = []

    async def emit(ev_type: str, data: dict) -> None:
        events.append(ev_type)

    ctx = RunExecutionContext(emit=emit)
    tok = current_run_context.set(ctx)
    try:
        res = await graph.ainvoke(
            {"thread_id": "th_fast", "run_id": "r_fast", "user_id": "u1", "user_query": "你好", "chat_history": []},
            config={"configurable": {"thread_id": "th_fast"}},
        )
        assert "DevPilot" in res["final_answer"]
        assert "tool_start" not in events
    finally:
        current_run_context.reset(tok)
