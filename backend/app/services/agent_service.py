"""Agent execution orchestration: LangGraph + Postgres Checkpointer + HITL + SSE replay."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import AsyncExitStack
from typing import Any, AsyncIterator

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

from app.core.config import get_settings
from app.core.db import db_pool
from app.core.redis_client import redis_runtime
from app.graph.builder import build_devpilot_graph
from app.graph.state import RunExecutionContext, current_run_context
from app.mcp_client.registry import mcp_registry
from app.observability.tracker import TraceRecorder


class AgentService:
    def __init__(self) -> None:
        self._stack: AsyncExitStack | None = None
        self._checkpointer: Any = None
        self._checkpointer_backend: str = "uninitialized"
        self._graph: Any = None
        self._cancel_flags: dict[str, bool] = {}

    @property
    def checkpointer_backend(self) -> str:
        return self._checkpointer_backend

    async def startup(self) -> None:
        settings = get_settings()
        await db_pool.open()
        await redis_runtime.connect()
        await mcp_registry.start()

        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        try:
            cp = await self._stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(settings.pg_dsn)
            )
            await cp.setup()
            self._checkpointer = cp
            self._checkpointer_backend = "postgres"
        except Exception as exc:
            # Graceful degradation if PG checkpointer setup fails in unit/offline mode
            self._checkpointer = MemorySaver()
            self._checkpointer_backend = f"memory_fallback ({exc})"

        self._graph = build_devpilot_graph(registry=mcp_registry, checkpointer=self._checkpointer)

    async def shutdown(self) -> None:
        await mcp_registry.stop()
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                pass
            self._stack = None
        await redis_runtime.close()
        await db_pool.close()

    def cancel_run(self, run_id: str) -> bool:
        if run_id in self._cancel_flags:
            self._cancel_flags[run_id] = True
            return True
        self._cancel_flags[run_id] = True
        return True

    async def _load_recent_history(self, thread_id: str, limit: int = 8) -> list[dict[str, str]]:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT role, content
                    FROM thread_messages
                    WHERE thread_id = %s
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (thread_id, limit),
                )
                rows = await cur.fetchall()
        rows.reverse()
        return [{"role": str(r["role"]), "content": str(r["content"])} for r in rows]

    async def _save_message(
        self, thread_id: str, run_id: str, role: str, content: str, metadata: dict[str, Any] | None = None
    ) -> None:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO thread_messages (thread_id, run_id, role, content, metadata)
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (thread_id, run_id, role, content, json.dumps(metadata or {}, ensure_ascii=False)),
                )

    async def _update_thread_state(
        self,
        thread_id: str,
        *,
        status: str,
        pending_approval_id: str | None = None,
        last_trace_id: str | None = None,
        title: str | None = None,
    ) -> None:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                if title:
                    await cur.execute(
                        """
                        UPDATE threads
                        SET status = %s,
                            pending_approval_id = %s,
                            last_trace_id = COALESCE(%s, last_trace_id),
                            title = %s,
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (status, pending_approval_id, last_trace_id, title[:80], thread_id),
                    )
                else:
                    await cur.execute(
                        """
                        UPDATE threads
                        SET status = %s,
                            pending_approval_id = %s,
                            last_trace_id = COALESCE(%s, last_trace_id),
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (status, pending_approval_id, last_trace_id, thread_id),
                    )

    async def _save_pending_approval(self, payload: dict[str, Any]) -> None:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO approval_requests
                        (id, thread_id, run_id, tool_name, server_name, arguments, risk_level, risk_reason, status)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, 'pending')
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (
                        payload["approval_id"],
                        payload["thread_id"],
                        payload["run_id"],
                        payload["tool_name"],
                        payload["server_name"],
                        json.dumps(payload.get("arguments") or {}, ensure_ascii=False),
                        payload.get("risk_level", "high"),
                        payload.get("risk_reason", ""),
                    ),
                )

    async def _resolve_approval_record(self, approval_id: str, approved: bool, comment: str) -> None:
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE approval_requests
                    SET status = %s, decision_comment = %s, resolved_at = NOW()
                    WHERE id = %s
                    """,
                    ("approved" if approved else "rejected", comment, approval_id),
                )

    async def stream_chat(
        self,
        *,
        thread_id: str,
        user_id: str,
        query: str,
        enable_hitl: bool | None = None,
        enable_compression: bool | None = None,
    ) -> AsyncIterator[str]:
        """Run DevPilot LangGraph workflow and yield SSE formatted frames."""
        settings = get_settings()
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        trace_id = f"tr_{uuid.uuid4().hex[:14]}"
        self._cancel_flags[run_id] = False

        history = await self._load_recent_history(thread_id)
        await self._save_message(thread_id, run_id, "user", query)
        title_update = query.strip().splitlines()[0][:50] if len(history) == 0 else None
        await self._update_thread_state(
            thread_id, status="running", pending_approval_id=None, last_trace_id=trace_id, title=title_update
        )

        initial_state = {
            "thread_id": thread_id,
            "run_id": run_id,
            "user_id": user_id,
            "user_query": query,
            "chat_history": history,
        }
        async for frame in self._execute_graph_stream(
            thread_id=thread_id,
            run_id=run_id,
            trace_id=trace_id,
            user_id=user_id,
            query_label=query,
            graph_input=initial_state,
            enable_hitl=settings.enable_hitl_approval if enable_hitl is None else enable_hitl,
            enable_compression=(
                settings.enable_context_compression if enable_compression is None else enable_compression
            ),
        ):
            yield frame

    async def stream_resume(
        self,
        *,
        thread_id: str,
        user_id: str,
        approval_id: str,
        approved: bool,
        comment: str = "",
    ) -> AsyncIterator[str]:
        """Resume an interrupted LangGraph run from PostgreSQL checkpointer with human decision."""
        settings = get_settings()
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        trace_id = f"tr_{uuid.uuid4().hex[:14]}"
        self._cancel_flags[run_id] = False

        await self._resolve_approval_record(approval_id, approved, comment)
        await self._update_thread_state(
            thread_id, status="running", pending_approval_id=None, last_trace_id=trace_id
        )

        resume_cmd = Command(resume={"approved": approved, "comment": comment})
        async for frame in self._execute_graph_stream(
            thread_id=thread_id,
            run_id=run_id,
            trace_id=trace_id,
            user_id=user_id,
            query_label=f"[HITL Resume {approval_id}] approved={approved}",
            graph_input=resume_cmd,
            enable_hitl=settings.enable_hitl_approval,
            enable_compression=settings.enable_context_compression,
        ):
            yield frame

    async def _execute_graph_stream(
        self,
        *,
        thread_id: str,
        run_id: str,
        trace_id: str,
        user_id: str,
        query_label: str,
        graph_input: Any,
        enable_hitl: bool,
        enable_compression: bool,
    ) -> AsyncIterator[str]:
        settings = get_settings()
        queue: asyncio.Queue[tuple[int, str, dict[str, Any]] | None] = asyncio.Queue()
        seq = 0
        trajectory_events: list[dict[str, Any]] = []

        async def emit(event_type: str, data: dict[str, Any]) -> None:
            nonlocal seq
            seq += 1
            payload = {"type": event_type, "run_id": run_id, "thread_id": thread_id, "data": data}
            if event_type != "answer_delta":
                trajectory_events.append({"type": event_type, **data})
            await redis_runtime.push_sse_event(run_id, seq, payload)
            await queue.put((seq, event_type, payload))

        tracer = TraceRecorder(
            trace_id=trace_id,
            thread_id=thread_id,
            run_id=run_id,
            user_id=user_id,
            name="devpilot_agent_run",
            input_text=query_label,
            model=settings.llm_model,
        )
        await tracer.start()

        await emit(
            "run_started",
            {
                "run_id": run_id,
                "trace_id": trace_id,
                "thread_id": thread_id,
                "model": settings.llm_model,
                "checkpointer": self._checkpointer_backend,
            },
        )

        async def _runner() -> None:
            ctx = RunExecutionContext(
                emit=emit,
                tracer=tracer,
                enable_hitl=enable_hitl,
                enable_compression=enable_compression,
                max_steps=settings.agent_max_steps,
                max_critic_retries=settings.agent_max_critic_retries,
                cancel_check=lambda: self._cancel_flags.get(run_id, False),
            )
            token = current_run_context.set(ctx)
            config = {"configurable": {"thread_id": thread_id}}
            try:
                result = await self._graph.ainvoke(graph_input, config=config)

                # Check if LangGraph paused on HITL interrupt()
                interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
                if interrupts:
                    first = interrupts[0]
                    approval_payload = getattr(first, "value", first)
                    if isinstance(approval_payload, dict):
                        approval_payload.setdefault("thread_id", thread_id)
                        approval_payload.setdefault("run_id", run_id)
                        await self._save_pending_approval(approval_payload)
                        await self._update_thread_state(
                            thread_id,
                            status="awaiting_approval",
                            pending_approval_id=approval_payload.get("approval_id"),
                            last_trace_id=trace_id,
                        )
                        summary = await tracer.finish(
                            status="awaiting_approval",
                            output_text=f"Paused for HITL approval: {approval_payload.get('tool_name')}",
                            metadata={"approval_id": approval_payload.get("approval_id")},
                        )
                        await emit(
                            "approval_required",
                            {**approval_payload, "trace_summary": summary},
                        )
                    return

                cancelled = self._cancel_flags.get(run_id, False)
                final_answer = (result.get("final_answer") if isinstance(result, dict) else "") or ""
                status = "cancelled" if cancelled else "completed"
                summary = await tracer.finish(
                    status=status,
                    output_text=final_answer,
                    metadata={
                        "terminated_reason": result.get("terminated_reason") if isinstance(result, dict) else status,
                        "loop_detected": result.get("loop_detected", False) if isinstance(result, dict) else False,
                    },
                )
                if final_answer:
                    await self._save_message(
                        thread_id,
                        run_id,
                        "assistant",
                        final_answer,
                        metadata={
                            "trace_id": trace_id,
                            "summary": summary,
                            "trajectory": trajectory_events[-30:],
                        },
                    )
                await self._update_thread_state(
                    thread_id, status=status, pending_approval_id=None, last_trace_id=trace_id
                )
                await emit(
                    "run_completed",
                    {
                        "status": status,
                        "final_answer": final_answer,
                        "trace_summary": summary,
                    },
                )
            except Exception as exc:
                summary = await tracer.finish(status="failed", output_text=str(exc))
                await self._update_thread_state(
                    thread_id, status="failed", pending_approval_id=None, last_trace_id=trace_id
                )
                await emit(
                    "run_error",
                    {"error": str(exc), "trace_summary": summary},
                )
            finally:
                current_run_context.reset(token)
                self._cancel_flags.pop(run_id, None)
                await queue.put(None)

        task = asyncio.create_task(_runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event_id, event_type, payload = item
                yield f"id: {event_id}\nevent: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            self._cancel_flags[run_id] = True
            raise
        finally:
            if not task.done():
                self._cancel_flags[run_id] = True
                try:
                    await asyncio.wait_for(task, timeout=2.0)
                except Exception:
                    task.cancel()


agent_service = AgentService()
