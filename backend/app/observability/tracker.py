"""Dual-write observability tracker: official Langfuse SDK + local PostgreSQL traces/spans."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.core.config import get_settings
from app.core.db import db_pool

# DeepSeek-Chat reference pricing (USD per 1M tokens) for deterministic local cost estimation
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_price, out_price = MODEL_PRICING_PER_1M.get(model.lower(), (0.27, 1.10))
    return round((prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0, 6)


def _safe_json(payload: Any, max_len: int = 4000) -> str:
    try:
        dumped = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        dumped = json.dumps({"raw": str(payload)}, ensure_ascii=False)
    if len(dumped) > max_len:
        return json.dumps({"truncated_preview": dumped[:max_len] + "..."}, ensure_ascii=False)
    return dumped


@dataclass
class TraceRecorder:
    trace_id: str
    thread_id: str
    run_id: str
    user_id: str
    name: str
    input_text: str
    model: str
    started_perf: float = field(default_factory=time.perf_counter)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    step_count: int = 0
    compression_saved_tokens: int = 0
    ttft_ms: float | None = None
    langfuse_synced: bool = False
    _lf_trace: Any = None
    _persist_to_db: bool = True

    def mark_ttft(self) -> None:
        if self.ttft_ms is None:
            self.ttft_ms = round((time.perf_counter() - self.started_perf) * 1000, 2)

    async def start(self) -> None:
        settings = get_settings()
        if settings.langfuse_enabled and settings.langfuse_public_key and settings.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                lf = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key,
                    host=settings.langfuse_host,
                )
                self._lf_trace = lf.trace(
                    id=self.trace_id,
                    name=self.name,
                    user_id=self.user_id,
                    session_id=self.thread_id,
                    input={"query": self.input_text},
                    metadata={"run_id": self.run_id, "model": self.model},
                )
                self.langfuse_synced = True
            except Exception:
                self.langfuse_synced = False

        if self._persist_to_db:
            try:
                async with db_pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO obs_traces
                                (id, thread_id, run_id, user_id, name, input_text, status, model, langfuse_synced)
                            VALUES (%s, %s, %s, %s, %s, %s, 'running', %s, %s)
                            ON CONFLICT (id) DO NOTHING
                            """,
                            (
                                self.trace_id,
                                self.thread_id,
                                self.run_id,
                                self.user_id,
                                self.name,
                                self.input_text,
                                self.model,
                                self.langfuse_synced,
                            ),
                        )
            except Exception:
                pass

    async def record_span(
        self,
        *,
        name: str,
        span_type: str,
        input_payload: dict[str, Any] | None = None,
        output_payload: dict[str, Any] | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: float = 0.0,
        status: str = "ok",
        error_message: str | None = None,
        parent_span_id: str | None = None,
    ) -> str:
        span_id = f"sp_{uuid.uuid4().hex[:14]}"
        self.prompt_tokens += max(0, prompt_tokens)
        self.completion_tokens += max(0, completion_tokens)
        if span_type in ("node", "tool"):
            self.step_count += 1

        if self._lf_trace is not None:
            try:
                if span_type == "llm":
                    self._lf_trace.generation(
                        name=name,
                        model=self.model,
                        input=input_payload or {},
                        output=output_payload or {},
                        usage={"input": prompt_tokens, "output": completion_tokens},
                        metadata={"latency_ms": latency_ms, "status": status},
                    )
                else:
                    self._lf_trace.span(
                        name=name,
                        input=input_payload or {},
                        output=output_payload or {},
                        metadata={"span_type": span_type, "latency_ms": latency_ms, "status": status},
                    )
            except Exception:
                pass

        if self._persist_to_db:
            now = datetime.now(timezone.utc)
            try:
                async with db_pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            INSERT INTO obs_spans
                                (id, trace_id, parent_span_id, name, span_type, status,
                                 input_payload, output_payload, prompt_tokens, completion_tokens,
                                 latency_ms, error_message, started_at, ended_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                span_id,
                                self.trace_id,
                                parent_span_id,
                                name,
                                span_type,
                                status,
                                _safe_json(input_payload or {}),
                                _safe_json(output_payload or {}),
                                prompt_tokens,
                                completion_tokens,
                                round(latency_ms, 2),
                                error_message,
                                now,
                                now,
                            ),
                        )
            except Exception:
                pass
        return span_id

    async def finish(
        self,
        *,
        status: str,
        output_text: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        total_latency_ms = round((time.perf_counter() - self.started_perf) * 1000, 2)
        total_tokens = self.prompt_tokens + self.completion_tokens
        cost_usd = estimate_cost_usd(self.model, self.prompt_tokens, self.completion_tokens)

        if self._lf_trace is not None:
            try:
                self._lf_trace.update(
                    output={"answer": (output_text or "")[:2000], "status": status},
                    metadata={
                        **(metadata or {}),
                        "total_tokens": total_tokens,
                        "estimated_cost_usd": cost_usd,
                        "latency_ms": total_latency_ms,
                    },
                )
            except Exception:
                pass

        if self._persist_to_db:
            try:
                async with db_pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            UPDATE obs_traces
                            SET output_text = %s,
                                status = %s,
                                total_prompt_tokens = %s,
                                total_completion_tokens = %s,
                                total_tokens = %s,
                                estimated_cost_usd = %s,
                                latency_ms = %s,
                                ttft_ms = %s,
                                step_count = %s,
                                compression_saved_tokens = %s,
                                metadata = %s::jsonb,
                                ended_at = NOW()
                            WHERE id = %s
                            """,
                            (
                                output_text,
                                status,
                                self.prompt_tokens,
                                self.completion_tokens,
                                total_tokens,
                                cost_usd,
                                total_latency_ms,
                                self.ttft_ms,
                                self.step_count,
                                self.compression_saved_tokens,
                                _safe_json(metadata or {}),
                                self.trace_id,
                            ),
                        )
            except Exception:
                pass

        return {
            "trace_id": self.trace_id,
            "status": status,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": total_tokens,
            "estimated_cost_usd": cost_usd,
            "latency_ms": total_latency_ms,
            "ttft_ms": self.ttft_ms,
            "step_count": self.step_count,
            "compression_saved_tokens": self.compression_saved_tokens,
            "langfuse_synced": self.langfuse_synced,
        }
