"""LangGraph state schema and per-run execution context (SSE emitter & TraceRecorder)."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypedDict

from app.observability.tracker import TraceRecorder

EventEmitter = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class RunExecutionContext:
    emit: EventEmitter
    tracer: TraceRecorder | None = None
    enable_hitl: bool = True
    enable_compression: bool = True
    max_steps: int = 8
    max_critic_retries: int = 2
    cancel_check: Callable[[], bool] | None = None


current_run_context: ContextVar[RunExecutionContext | None] = ContextVar(
    "devpilot_run_context", default=None
)


class DevPilotState(TypedDict, total=False):
    thread_id: str
    run_id: str
    user_id: str
    user_query: str
    chat_history: list[dict[str, str]]

    # Planner output
    plan: dict[str, Any]

    # Tool trajectory & context engineering
    observations: list[dict[str, Any]]
    compressed_digest: str
    compression_saved_tokens: int
    tool_call_signatures: list[str]

    # Pending tool call & HITL approval
    pending_tool_call: dict[str, Any] | None
    approval_decision: dict[str, Any] | None

    # Execution governance
    step_count: int
    loop_detected: bool
    executor_note: str
    ready_for_critic: bool

    # Critic & Synthesis
    critic_retries: int
    critic_verdict: str  # pass | retry | degrade
    critic_feedback: str
    final_answer: str
    terminated_reason: str
