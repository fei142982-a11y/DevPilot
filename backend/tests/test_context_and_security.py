"""Unit tests for context compression, JWT auth, token-bucket rate limiter, and SSE replay."""

from __future__ import annotations

import pytest

from app.core.redis_client import RedisRuntime
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.graph.context_manager import compress_observations, estimate_tokens, format_working_memory


def test_password_and_jwt_roundtrip():
    hashed = hash_password("secret-pass-123")
    assert verify_password("secret-pass-123", hashed) is True
    assert verify_password("wrong-pass", hashed) is False

    token = create_access_token("usr_001", "alice", "engineer")
    payload = decode_access_token(token)
    assert payload["sub"] == "usr_001"
    assert payload["username"] == "alice"
    assert payload["role"] == "engineer"


def test_context_compression_reduces_tokens_and_preserves_evidence():
    long_obs = []
    for i in range(7):
        body = f"file app/module_{i}.py line {i * 10}\n" + ("x = 1234567890 # verbose trace output\n" * 60)
        long_obs.append(
            {
                "tool_name": "read_file_range",
                "arguments": {"path": f"app/module_{i}.py", "start_line": 1, "end_line": 60},
                "ok": True,
                "output": {"path": f"app/module_{i}.py", "start_line": 1, "end_line": 60, "total_lines": 120},
                "output_text": body,
            }
        )

    raw_before = sum(estimate_tokens(o["output_text"]) for o in long_obs)
    comp = compress_observations(long_obs, window_size=2, max_raw_tokens=800, enabled=True)
    assert comp.compressed is True
    assert comp.saved_tokens > 400
    assert len(comp.recent_observations) == 2
    assert "app/module_0.py" in comp.digest

    rendered = format_working_memory(comp.digest, comp.recent_observations)
    assert estimate_tokens(rendered) < raw_before * 0.55


@pytest.mark.asyncio
async def test_rate_limiter_and_sse_replay_fallback():
    rt = RedisRuntime()
    # Explicitly test in-memory fallback without requiring live Redis
    allowed_count = 0
    blocked_count = 0
    for _ in range(25):
        res = await rt.check_rate_limit("unit_test_user", cost=1.0)
        if res.allowed:
            allowed_count += 1
        else:
            blocked_count += 1
    assert allowed_count >= 18
    assert blocked_count >= 3

    await rt.push_sse_event("run_xyz", 1, {"type": "plan_created", "data": {"step": 1}})
    await rt.push_sse_event("run_xyz", 2, {"type": "tool_start", "data": {"tool": "search_code"}})
    await rt.push_sse_event("run_xyz", 3, {"type": "tool_result", "data": {"ok": True}})

    replayed = await rt.read_sse_events_after("run_xyz", 1)
    assert [eid for eid, _ in replayed] == [2, 3]
