"""FastAPI REST & SSE endpoints for DevPilot."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.db import db_pool
from app.core.redis_client import redis_runtime
from app.core.security import create_access_token, get_current_user, hash_password, verify_password
from app.mcp_client.registry import mcp_registry
from app.mcp_servers.sandbox_guard import IGNORED_DIRS, resolve_safe_path
from app.services.agent_service import agent_service

router = APIRouter(prefix="/api")


# ----------------------------- Pydantic Schemas -----------------------------
class AuthLoginRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=3, max_length=128)


class CreateThreadRequest(BaseModel):
    title: str = Field(default="新建研发会话", max_length=120)


class ChatStreamRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    enable_hitl: bool | None = None
    enable_compression: bool | None = None


class ApprovalResumeRequest(BaseModel):
    approved: bool
    comment: str = Field(default="", max_length=500)


# ----------------------------- Health & System ------------------------------
@router.get("/health")
async def health_check() -> dict[str, Any]:
    settings = get_settings()
    pg_ok = False
    try:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1")
                pg_ok = True
    except Exception:
        pg_ok = False

    servers = mcp_registry.server_statuses()
    connected_servers = sum(1 for s in servers if s.get("status") == "connected")
    return {
        "status": "ok" if pg_ok and connected_servers > 0 else "degraded",
        "service": "DevPilot",
        "model": settings.llm_model,
        "postgres": "connected" if pg_ok else "error",
        "checkpointer": agent_service.checkpointer_backend,
        "redis": "connected" if redis_runtime.is_redis_connected else "memory_fallback",
        "langfuse": "enabled" if (settings.langfuse_enabled and settings.langfuse_public_key) else "local_pg_dual_ready",
        "mcp_servers": servers,
        "mcp_tool_count": len(mcp_registry.list_tools()),
    }


# ----------------------------- JWT Auth -------------------------------------
@router.post("/auth/login")
async def login(body: AuthLoginRequest) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, username, password_hash, role FROM users WHERE username = %s",
                (body.username.strip(),),
            )
            user = await cur.fetchone()
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    token = create_access_token(user["id"], user["username"], user["role"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user["id"], "username": user["username"], "role": user["role"]},
    }


@router.post("/auth/register")
async def register(body: AuthLoginRequest) -> dict[str, Any]:
    username = body.username.strip()
    user_id = f"usr_{uuid.uuid4().hex[:12]}"
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1 FROM users WHERE username = %s", (username,))
            if await cur.fetchone() is not None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已存在")
            await cur.execute(
                "INSERT INTO users (id, username, password_hash, role) VALUES (%s, %s, %s, 'engineer')",
                (user_id, username, hash_password(body.password)),
            )
    token = create_access_token(user_id, username, "engineer")
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user_id, "username": username, "role": "engineer"},
    }


@router.get("/auth/me")
async def me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"user": user}


# ----------------------------- MCP Discovery --------------------------------
@router.get("/mcp/tools")
async def list_mcp_tools(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "servers": mcp_registry.server_statuses(),
        "tools": [
            {
                "name": t.name,
                "server_name": t.server_name,
                "description": t.description,
                "requires_approval": t.risk_policy.requires_approval,
                "risk_level": t.risk_policy.risk_level,
                "risk_reason": t.risk_policy.reason,
                "input_schema": t.input_schema,
            }
            for t in mcp_registry.list_tools()
        ],
    }


# ----------------------------- Threads --------------------------------------
@router.get("/threads")
async def list_threads(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, title, status, pending_approval_id, last_trace_id, created_at, updated_at
                FROM threads
                WHERE user_id = %s
                ORDER BY updated_at DESC
                LIMIT 50
                """,
                (user["id"],),
            )
            rows = await cur.fetchall()
    return {"threads": rows}


@router.post("/threads")
async def create_thread(
    body: CreateThreadRequest, user: dict[str, Any] = Depends(get_current_user)
) -> dict[str, Any]:
    thread_id = f"th_{uuid.uuid4().hex[:12]}"
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO threads (id, user_id, title, status)
                VALUES (%s, %s, %s, 'idle')
                RETURNING id, title, status, pending_approval_id, last_trace_id, created_at, updated_at
                """,
                (thread_id, user["id"], body.title.strip() or "新建研发会话"),
            )
            row = await cur.fetchone()
    return {"thread": row}


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT * FROM threads WHERE id = %s AND user_id = %s",
                (thread_id, user["id"]),
            )
            thread = await cur.fetchone()
            if not thread:
                raise HTTPException(status_code=404, detail="Thread not found")

            await cur.execute(
                """
                SELECT id, run_id, role, content, metadata, created_at
                FROM thread_messages
                WHERE thread_id = %s
                ORDER BY id ASC
                """,
                (thread_id,),
            )
            messages = await cur.fetchall()

            pending_approval = None
            if thread.get("pending_approval_id"):
                await cur.execute(
                    "SELECT * FROM approval_requests WHERE id = %s",
                    (thread["pending_approval_id"],),
                )
                pending_approval = await cur.fetchone()

    return {
        "thread": thread,
        "messages": messages,
        "pending_approval": pending_approval,
    }


@router.delete("/threads/{thread_id}")
async def delete_thread(thread_id: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM threads WHERE id = %s AND user_id = %s RETURNING id",
                (thread_id, user["id"]),
            )
            row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Thread not found")
    return {"deleted": thread_id}


# ----------------------------- Agent Streaming & HITL -----------------------
@router.post("/threads/{thread_id}/chat/stream")
async def chat_stream(
    thread_id: str,
    body: ChatStreamRequest,
    user: dict[str, Any] = Depends(get_current_user),
):
    rl = await redis_runtime.check_rate_limit(f"user:{user['id']}", cost=1.0)
    if not rl.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求频率超限（令牌桶触发限流），请稍后重试。",
            headers={"X-RateLimit-Remaining": str(rl.remaining), "X-RateLimit-Backend": rl.backend},
        )

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id FROM threads WHERE id = %s AND user_id = %s",
                (thread_id, user["id"]),
            )
            if await cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Thread not found")

    generator = agent_service.stream_chat(
        thread_id=thread_id,
        user_id=user["id"],
        query=body.query,
        enable_hitl=body.enable_hitl,
        enable_compression=body.enable_compression,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-RateLimit-Remaining": str(rl.remaining),
            "X-RateLimit-Backend": rl.backend,
        },
    )


@router.post("/threads/{thread_id}/approvals/{approval_id}/resume/stream")
async def resume_approval_stream(
    thread_id: str,
    approval_id: str,
    body: ApprovalResumeRequest,
    user: dict[str, Any] = Depends(get_current_user),
):
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT a.id, a.status
                FROM approval_requests a
                JOIN threads t ON t.id = a.thread_id
                WHERE a.id = %s AND a.thread_id = %s AND t.user_id = %s
                """,
                (approval_id, thread_id, user["id"]),
            )
            rec = await cur.fetchone()
    if not rec:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if rec["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"Approval already resolved: {rec['status']}")

    generator = agent_service.stream_resume(
        thread_id=thread_id,
        user_id=user["id"],
        approval_id=approval_id,
        approved=body.approved,
        comment=body.comment,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    agent_service.cancel_run(run_id)
    return {"run_id": run_id, "cancelled": True}


@router.get("/runs/{run_id}/events")
async def replay_run_events(
    run_id: str,
    last_event_id: int = Query(default=0, ge=0),
    header_last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    cursor = last_event_id
    if header_last_event_id and header_last_event_id.isdigit():
        cursor = max(cursor, int(header_last_event_id))
    events = await redis_runtime.read_sse_events_after(run_id, cursor)
    return {
        "run_id": run_id,
        "after_event_id": cursor,
        "count": len(events),
        "events": [{"id": eid, "payload": payload} for eid, payload in events],
    }


# ----------------------------- Observability --------------------------------
@router.get("/observability/summary")
async def observability_summary(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    COUNT(*)::int AS total_traces,
                    COALESCE(SUM(total_tokens), 0)::bigint AS total_tokens,
                    COALESCE(SUM(compression_saved_tokens), 0)::bigint AS total_saved_tokens,
                    COALESCE(SUM(estimated_cost_usd), 0)::double precision AS total_cost_usd,
                    COALESCE(AVG(latency_ms), 0)::double precision AS avg_latency_ms,
                    COALESCE(AVG(ttft_ms), 0)::double precision AS avg_ttft_ms,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END)::int AS completed_count,
                    SUM(CASE WHEN status = 'awaiting_approval' THEN 1 ELSE 0 END)::int AS awaiting_count
                FROM obs_traces
                """
            )
            stats = await cur.fetchone()
    return {"summary": stats}


@router.get("/observability/traces")
async def list_traces(
    limit: int = Query(default=20, ge=1, le=100),
    thread_id: str | None = Query(default=None),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            if thread_id:
                await cur.execute(
                    """
                    SELECT id, thread_id, run_id, name, input_text, status, model,
                           total_prompt_tokens, total_completion_tokens, total_tokens,
                           estimated_cost_usd, latency_ms, ttft_ms, step_count,
                           compression_saved_tokens, langfuse_synced, started_at, ended_at
                    FROM obs_traces
                    WHERE thread_id = %s
                    ORDER BY started_at DESC
                    LIMIT %s
                    """,
                    (thread_id, limit),
                )
            else:
                await cur.execute(
                    """
                    SELECT id, thread_id, run_id, name, input_text, status, model,
                           total_prompt_tokens, total_completion_tokens, total_tokens,
                           estimated_cost_usd, latency_ms, ttft_ms, step_count,
                           compression_saved_tokens, langfuse_synced, started_at, ended_at
                    FROM obs_traces
                    ORDER BY started_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
            rows = await cur.fetchall()
    return {"traces": rows}


@router.get("/observability/traces/{trace_id}")
async def get_trace_detail(trace_id: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT * FROM obs_traces WHERE id = %s", (trace_id,))
            trace = await cur.fetchone()
            if not trace:
                raise HTTPException(status_code=404, detail="Trace not found")
            await cur.execute(
                """
                SELECT id, name, span_type, status, input_payload, output_payload,
                       prompt_tokens, completion_tokens, latency_ms, error_message, started_at
                FROM obs_spans
                WHERE trace_id = %s
                ORDER BY started_at ASC
                """,
                (trace_id,),
            )
            spans = await cur.fetchall()
    return {"trace": trace, "spans": spans}


# ----------------------------- Sandbox Explorer -----------------------------
@router.get("/sandbox/files")
async def list_sandbox_files(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    root = get_settings().resolved_sandbox_path
    files: list[dict[str, Any]] = []
    if root.exists():
        for path in sorted(root.rglob("*")):
            if any(part in IGNORED_DIRS for part in path.parts):
                continue
            if path.is_file():
                files.append(
                    {
                        "path": path.relative_to(root).as_posix(),
                        "size_bytes": path.stat().st_size,
                    }
                )
    return {"root": root.name, "files": files}


@router.get("/sandbox/file")
async def read_sandbox_file(
    path: str = Query(..., min_length=1),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    root = get_settings().resolved_sandbox_path
    try:
        target = resolve_safe_path(path, root)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    return {
        "path": target.relative_to(root).as_posix(),
        "content": target.read_text(encoding="utf-8", errors="replace"),
    }
