"""Async OpenAI-compatible LLM wrapper supporting JSON mode, Tool Calling, and SSE streaming."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from app.core.config import get_settings


@dataclass
class LLMCallResult:
    content: str
    tool_calls: list[dict[str, Any]]
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    model: str


class LLMClient:
    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            settings = get_settings()
            self._client = AsyncOpenAI(
                api_key=settings.llm_api_key or "missing-key",
                base_url=settings.llm_base_url,
                timeout=float(settings.llm_timeout_sec),
                max_retries=2,
            )
        return self._client

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int = 1200,
    ) -> LLMCallResult:
        settings = get_settings()
        client = self._get_client()
        started = time.perf_counter()

        kwargs: dict[str, Any] = {
            "model": settings.llm_model,
            "messages": messages,
            "temperature": settings.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        elif json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        resp = await client.chat.completions.create(**kwargs)
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        choice = resp.choices[0]
        msg = choice.message

        parsed_tool_calls: list[dict[str, Any]] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                raw_args = tc.function.arguments or "{}"
                try:
                    args_obj = json.loads(raw_args)
                except Exception:
                    args_obj = {"_raw": raw_args}
                parsed_tool_calls.append(
                    {
                        "id": tc.id,
                        "name": tc.function.name,
                        "arguments": args_obj,
                    }
                )

        usage = resp.usage
        return LLMCallResult(
            content=(msg.content or "").strip(),
            tool_calls=parsed_tool_calls,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            latency_ms=latency_ms,
            model=settings.llm_model,
        )

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int = 1600,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield incremental text deltas and a final usage summary chunk."""
        settings = get_settings()
        client = self._get_client()
        started = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        collected: list[str] = []

        stream = await client.chat.completions.create(
            model=settings.llm_model,
            messages=messages,
            temperature=settings.llm_temperature if temperature is None else temperature,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},
        )
        async for chunk in stream:
            if getattr(chunk, "usage", None) is not None:
                prompt_tokens = int(getattr(chunk.usage, "prompt_tokens", 0) or 0)
                completion_tokens = int(getattr(chunk.usage, "completion_tokens", 0) or 0)
            if chunk.choices:
                delta = chunk.choices[0].delta
                if delta and delta.content:
                    collected.append(delta.content)
                    yield {"type": "token", "text": delta.content}

        yield {
            "type": "done",
            "full_text": "".join(collected),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse a JSON object from LLM output, stripping markdown code fences if present."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


llm_client = LLMClient()
