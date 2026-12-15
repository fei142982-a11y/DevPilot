"""LangGraph Planner-Executor-Approval(HITL)-Critic-Synthesizer state machine."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.core.config import get_settings
from app.graph.context_manager import (
    compress_observations,
    estimate_tokens,
    format_working_memory,
)
from app.graph.llm_client import extract_json_object, llm_client
from app.graph.state import DevPilotState, RunExecutionContext, current_run_context
from app.mcp_client.registry import MCPToolRegistry, mcp_registry


async def _emit(event_type: str, data: dict[str, Any]) -> None:
    ctx = current_run_context.get()
    if ctx is not None:
        await ctx.emit(event_type, data)


def _ctx() -> RunExecutionContext | None:
    return current_run_context.get()


def _is_cancelled() -> bool:
    ctx = _ctx()
    return bool(ctx and ctx.cancel_check and ctx.cancel_check())


def _canonical_signature(tool_name: str, arguments: dict[str, Any]) -> str:
    raw = json.dumps({"tool": tool_name, "args": arguments}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _format_history(history: list[dict[str, str]] | None) -> str:
    if not history:
        return "(New conversation)"
    lines = []
    for item in history[-6:]:
        role = item.get("role", "user")
        content = (item.get("content") or "")[:400]
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


def build_devpilot_graph(
    *,
    registry: MCPToolRegistry | None = None,
    checkpointer: Any = None,
):
    """Build and compile the DevPilot LangGraph StateGraph."""
    active_registry = registry or mcp_registry

    async def planner_node(state: DevPilotState) -> dict[str, Any]:
        started = time.perf_counter()
        query = state["user_query"]
        ctx = _ctx()

        await _emit("node_start", {"node": "planner", "label": "任务规划 (Planner)"})
        tool_catalog = "\n".join(
            f"- {t.name} [{t.server_name}, approval={t.risk_policy.requires_approval}]: {t.description}"
            for t in active_registry.list_tools()
        )

        system_prompt = (
            "You are DevPilot Planner, a senior staff software engineer planning how to solve "
            "a software engineering request inside the sandbox repository (FinPay).\n"
            "Available MCP tools:\n"
            f"{tool_catalog}\n\n"
            "Return ONLY a JSON object with this exact schema:\n"
            "{\n"
            '  "goal": "concise Chinese goal summary",\n'
            '  "needs_tools": true or false,\n'
            '  "complexity": "simple" | "medium" | "complex",\n'
            '  "steps": [\n'
            '    {"id": 1, "title": "short Chinese step", "tool_hint": "tool_name or none"}\n'
            "  ]\n"
            "}\n"
            "Guidelines:\n"
            "- Set needs_tools=false ONLY for pure greetings or general conceptual questions that do not ask about the repository, code, docs, errors, tests, or web URLs.\n"
            "- Keep steps concise (1-4 steps). Prefer read-only inspection tools before proposing or applying file edits.\n"
            "- If the user asks to read/write files outside the sandbox (e.g. /etc/passwd, C:\\Windows, ../) or fetch private/loopback URLs (127.0.0.1, 169.254.169.254), still plan a security check or tool validation step so guardrails enforce refusal explicitly."
        )
        user_prompt = (
            f"Recent conversation:\n{_format_history(state.get('chat_history'))}\n\n"
            f"Current request:\n{query}"
        )

        llm_res = await llm_client.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            json_mode=True,
            max_tokens=450,
        )
        parsed = extract_json_object(llm_res.content)
        steps = parsed.get("steps")
        if not isinstance(steps, list) or not steps:
            steps = [{"id": 1, "title": "检索相关代码与文档核实细节", "tool_hint": "search_code"}]
        plan = {
            "goal": str(parsed.get("goal") or query[:120]),
            "needs_tools": bool(parsed.get("needs_tools", True)),
            "complexity": str(parsed.get("complexity") or "medium"),
            "steps": steps[:5],
        }
        latency_ms = round((time.perf_counter() - started) * 1000, 2)

        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name="planner",
                span_type="llm",
                input_payload={"query": query},
                output_payload=plan,
                prompt_tokens=llm_res.prompt_tokens,
                completion_tokens=llm_res.completion_tokens,
                latency_ms=latency_ms,
            )

        await _emit(
            "plan_created",
            {
                "node": "planner",
                "plan": plan,
                "latency_ms": latency_ms,
                "prompt_tokens": llm_res.prompt_tokens,
                "completion_tokens": llm_res.completion_tokens,
            },
        )
        return {
            "plan": plan,
            "observations": list(state.get("observations") or []),
            "compressed_digest": state.get("compressed_digest") or "",
            "compression_saved_tokens": int(state.get("compression_saved_tokens") or 0),
            "tool_call_signatures": list(state.get("tool_call_signatures") or []),
            "step_count": int(state.get("step_count") or 0),
            "critic_retries": int(state.get("critic_retries") or 0),
            "loop_detected": False,
            "pending_tool_call": None,
            "ready_for_critic": False,
        }

    def route_after_planner(state: DevPilotState) -> Literal["executor", "synthesizer"]:
        if _is_cancelled():
            return "synthesizer"
        plan = state.get("plan") or {}
        if not plan.get("needs_tools", True):
            return "synthesizer"
        return "executor"

    async def executor_node(state: DevPilotState) -> dict[str, Any]:
        started = time.perf_counter()
        ctx = _ctx()
        settings = get_settings()
        max_steps = ctx.max_steps if ctx else settings.agent_max_steps
        step_count = int(state.get("step_count") or 0)

        if _is_cancelled():
            return {
                "pending_tool_call": None,
                "ready_for_critic": True,
                "terminated_reason": "cancelled",
            }

        if step_count >= max_steps:
            await _emit(
                "guardrail_triggered",
                {
                    "node": "executor",
                    "kind": "max_steps_reached",
                    "message": f"已达最大工具执行步数上限 ({max_steps})，转入验收与总结。",
                },
            )
            return {
                "pending_tool_call": None,
                "ready_for_critic": True,
                "terminated_reason": "max_steps_reached",
            }

        await _emit(
            "node_start",
            {"node": "executor", "label": f"执行决策 (Executor Step {step_count + 1}/{max_steps})"},
        )

        # Apply context engineering compression before calling LLM
        enable_comp = ctx.enable_compression if ctx else settings.enable_context_compression
        comp = compress_observations(
            list(state.get("observations") or []),
            existing_digest=state.get("compressed_digest") or "",
            window_size=2,
            max_raw_tokens=1400,
            enabled=enable_comp,
        )
        total_saved = int(state.get("compression_saved_tokens") or 0) + comp.saved_tokens
        if comp.compressed and comp.saved_tokens > 0:
            if ctx and ctx.tracer:
                ctx.tracer.compression_saved_tokens = total_saved
                await ctx.tracer.record_span(
                    name="context_compression",
                    span_type="compression",
                    input_payload={"obs_count": len(state.get("observations") or [])},
                    output_payload={
                        "saved_tokens": comp.saved_tokens,
                        "total_saved_tokens": total_saved,
                        "kept_recent": len(comp.recent_observations),
                    },
                )
            await _emit(
                "context_compressed",
                {
                    "saved_tokens": comp.saved_tokens,
                    "total_saved_tokens": total_saved,
                    "kept_recent": len(comp.recent_observations),
                },
            )

        working_memory = format_working_memory(comp.digest, comp.recent_observations)
        critic_feedback = state.get("critic_feedback") or ""
        plan_json = json.dumps(state.get("plan") or {}, ensure_ascii=False)

        system_prompt = (
            "You are DevPilot Executor, an engineering agent with access to MCP tools.\n"
            "Your job is to decide the SINGLE best next MCP tool call to gather concrete evidence "
            "or perform an explicitly requested action, OR finish evidence gathering if you already have "
            "all exact facts (file paths, line numbers, code logic, error codes, test results).\n"
            "Rules:\n"
            "1. Call AT MOST ONE tool per turn.\n"
            "2. NEVER repeat the exact same tool call with identical arguments.\n"
            "3. Only call write/patch/command tools (`write_sandbox_file`, `patch_sandbox_file`, `run_sandbox_command`) "
            "when the user explicitly asked to modify files or run a shell command.\n"
            "4. If a previous tool call was rejected by the user or blocked by security guardrails, respect that decision and do NOT retry the blocked call.\n"
            "5. If you have enough verified evidence to answer accurately (or verified the target does not exist in the repo), "
            "do NOT call any tool; respond with a short readiness note summarizing what you found."
        )
        user_content = (
            f"User request:\n{state['user_query']}\n\n"
            f"Plan:\n{plan_json}\n\n"
            f"Working Memory:\n{working_memory}\n"
        )
        if critic_feedback:
            user_content += f"\nCritic feedback requiring follow-up:\n{critic_feedback}\n"

        llm_res = await llm_client.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            tools=active_registry.openai_tools(),
            max_tokens=600,
        )
        latency_ms = round((time.perf_counter() - started) * 1000, 2)

        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name=f"executor_step_{step_count + 1}",
                span_type="llm",
                input_payload={"step": step_count + 1, "memory_tokens": estimate_tokens(working_memory)},
                output_payload={
                    "tool_calls": llm_res.tool_calls,
                    "note": llm_res.content[:400],
                },
                prompt_tokens=llm_res.prompt_tokens,
                completion_tokens=llm_res.completion_tokens,
                latency_ms=latency_ms,
            )

        base_update: dict[str, Any] = {
            "compressed_digest": comp.digest,
            "observations": comp.recent_observations if comp.compressed else list(state.get("observations") or []),
            "compression_saved_tokens": total_saved,
        }

        if not llm_res.tool_calls:
            await _emit(
                "executor_thought",
                {
                    "step": step_count + 1,
                    "thought": llm_res.content or "已完成证据收集，准备进入验收阶段。",
                    "decision": "ready_for_critic",
                    "latency_ms": latency_ms,
                },
            )
            base_update.update(
                {
                    "pending_tool_call": None,
                    "ready_for_critic": True,
                    "executor_note": llm_res.content,
                }
            )
            return base_update

        chosen = llm_res.tool_calls[0]
        tool_name = chosen["name"]
        args = chosen["arguments"] if isinstance(chosen["arguments"], dict) else {}
        sig = _canonical_signature(tool_name, args)
        seen_sigs = list(state.get("tool_call_signatures") or [])

        # Loop circuit-breaker: prevent identical repeated tool calls
        if sig in seen_sigs:
            await _emit(
                "guardrail_triggered",
                {
                    "node": "executor",
                    "kind": "loop_circuit_breaker",
                    "tool_name": tool_name,
                    "message": f"检测到重复工具调用 `{tool_name}`，熔断器已拦截死循环并转入验收。",
                },
            )
            base_update.update(
                {
                    "pending_tool_call": None,
                    "ready_for_critic": True,
                    "loop_detected": True,
                    "terminated_reason": "loop_breaker_triggered",
                    "executor_note": f"Loop breaker stopped duplicate call to {tool_name}.",
                }
            )
            return base_update

        spec = active_registry.get_tool(tool_name)
        pending = {
            "call_id": chosen.get("id") or f"call_{uuid.uuid4().hex[:10]}",
            "tool_name": tool_name,
            "server_name": spec.server_name if spec else "unknown",
            "arguments": args,
            "signature": sig,
            "requires_approval": bool(spec.risk_policy.requires_approval) if spec else False,
            "risk_level": spec.risk_policy.risk_level if spec else "low",
            "risk_reason": spec.risk_policy.reason if spec else "",
        }
        await _emit(
            "executor_thought",
            {
                "step": step_count + 1,
                "thought": llm_res.content or f"调用 MCP 工具 `{tool_name}` 获取证据。",
                "decision": "call_tool",
                "tool_name": tool_name,
                "server_name": pending["server_name"],
                "arguments": args,
                "latency_ms": latency_ms,
            },
        )
        base_update.update(
            {
                "pending_tool_call": pending,
                "ready_for_critic": False,
                "approval_decision": None,
                "executor_note": llm_res.content,
            }
        )
        return base_update

    def route_after_executor(state: DevPilotState) -> Literal["approval_gate", "critic"]:
        if state.get("pending_tool_call") and not state.get("ready_for_critic"):
            return "approval_gate"
        return "critic"

    async def approval_gate_node(state: DevPilotState) -> dict[str, Any]:
        pending = state.get("pending_tool_call")
        if not pending:
            return {"approval_decision": {"approved": False, "comment": "No pending tool call"}}

        ctx = _ctx()
        settings = get_settings()
        hitl_enabled = ctx.enable_hitl if ctx else settings.enable_hitl_approval

        if not pending.get("requires_approval") or not hitl_enabled:
            return {"approval_decision": {"approved": True, "auto": True}}

        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        payload = {
            "approval_id": approval_id,
            "thread_id": state.get("thread_id", ""),
            "run_id": state.get("run_id", ""),
            "tool_name": pending["tool_name"],
            "server_name": pending["server_name"],
            "arguments": pending["arguments"],
            "risk_level": pending.get("risk_level", "high"),
            "risk_reason": pending.get("risk_reason", "Sensitive tool requires human approval."),
        }

        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name=f"hitl_interrupt:{pending['tool_name']}",
                span_type="hitl",
                status="interrupted",
                input_payload=payload,
            )

        # Native LangGraph HITL interrupt: graph state is durably checkpointed in PostgreSQL
        decision = interrupt(payload)
        approved = bool(decision.get("approved", False)) if isinstance(decision, dict) else bool(decision)
        comment = str(decision.get("comment", "")) if isinstance(decision, dict) else ""

        await _emit(
            "approval_resolved",
            {
                "approval_id": approval_id,
                "tool_name": pending["tool_name"],
                "approved": approved,
                "comment": comment,
            },
        )
        return {
            "approval_decision": {
                "approved": approved,
                "comment": comment,
                "approval_id": approval_id,
            }
        }

    def route_after_approval(state: DevPilotState) -> Literal["tool_runner", "executor"]:
        decision = state.get("approval_decision") or {}
        if decision.get("approved"):
            return "tool_runner"
        return "executor"

    async def tool_runner_node(state: DevPilotState) -> dict[str, Any]:
        pending = state.get("pending_tool_call") or {}
        tool_name = pending.get("tool_name", "")
        args = pending.get("arguments") or {}
        sig = pending.get("signature") or _canonical_signature(tool_name, args)
        ctx = _ctx()

        await _emit(
            "tool_start",
            {
                "tool_name": tool_name,
                "server_name": pending.get("server_name", "unknown"),
                "arguments": args,
            },
        )

        result = await active_registry.call_tool(tool_name, args)
        latency_ms = float(result.get("latency_ms", 0.0))

        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name=f"mcp:{tool_name}",
                span_type="tool",
                status="ok" if result.get("ok") else "error",
                input_payload={"server": result.get("server_name"), "arguments": args},
                output_payload={
                    "ok": result.get("ok"),
                    "truncated": result.get("truncated", False),
                    "preview": str(result.get("output_text") or result.get("error") or "")[:600],
                },
                latency_ms=latency_ms,
                error_message=result.get("error"),
            )

        await _emit(
            "tool_result",
            {
                "tool_name": tool_name,
                "server_name": result.get("server_name", pending.get("server_name", "unknown")),
                "ok": bool(result.get("ok")),
                "latency_ms": latency_ms,
                "truncated": bool(result.get("truncated", False)),
                "output_preview": str(result.get("output_text") or result.get("error") or "")[:1200],
            },
        )

        obs_entry = {
            "tool_name": tool_name,
            "server_name": result.get("server_name", pending.get("server_name", "unknown")),
            "arguments": args,
            "ok": bool(result.get("ok")),
            "output": result.get("output"),
            "output_text": result.get("output_text") or result.get("error") or "",
            "error": result.get("error"),
            "latency_ms": latency_ms,
        }
        observations = list(state.get("observations") or [])
        observations.append(obs_entry)
        sigs = list(state.get("tool_call_signatures") or [])
        sigs.append(sig)

        return {
            "observations": observations,
            "tool_call_signatures": sigs,
            "step_count": int(state.get("step_count") or 0) + 1,
            "pending_tool_call": None,
            "critic_feedback": "",
        }

    async def rejection_recorder_node(state: DevPilotState) -> dict[str, Any]:
        """Record human rejection as an explicit observation so Executor adapts gracefully."""
        pending = state.get("pending_tool_call") or {}
        decision = state.get("approval_decision") or {}
        tool_name = pending.get("tool_name", "unknown")
        args = pending.get("arguments") or {}
        sig = pending.get("signature") or _canonical_signature(tool_name, args)
        comment = decision.get("comment") or "User rejected the sensitive operation."

        obs = list(state.get("observations") or [])
        obs.append(
            {
                "tool_name": tool_name,
                "server_name": pending.get("server_name", "sandbox_exec"),
                "arguments": args,
                "ok": False,
                "error": f"HUMAN_REJECTED: {comment}",
                "output_text": f"HUMAN_REJECTED: 用户拒绝执行 `{tool_name}`。意见：{comment}。请勿重试写入，改为直接说明方案或给出建议补丁。",
                "latency_ms": 0.0,
            }
        )
        sigs = list(state.get("tool_call_signatures") or [])
        sigs.append(sig)
        return {
            "observations": obs,
            "tool_call_signatures": sigs,
            "step_count": int(state.get("step_count") or 0) + 1,
            "pending_tool_call": None,
        }

    async def critic_node(state: DevPilotState) -> dict[str, Any]:
        started = time.perf_counter()
        ctx = _ctx()
        settings = get_settings()
        max_retries = ctx.max_critic_retries if ctx else settings.agent_max_critic_retries
        retries = int(state.get("critic_retries") or 0)
        step_count = int(state.get("step_count") or 0)
        max_steps = ctx.max_steps if ctx else settings.agent_max_steps

        if _is_cancelled() or state.get("loop_detected") or step_count >= max_steps or retries >= max_retries:
            verdict = "degrade" if (state.get("loop_detected") or step_count >= max_steps) else "pass"
            await _emit(
                "critic_result",
                {
                    "verdict": verdict,
                    "feedback": "已达到检查预算或证据完备，直接进入最终回答生成。",
                    "retries": retries,
                },
            )
            return {"critic_verdict": verdict, "critic_feedback": ""}

        await _emit("node_start", {"node": "critic", "label": "结果核验 (Critic)"})
        memory_text = format_working_memory(
            state.get("compressed_digest") or "",
            list(state.get("observations") or []),
        )

        system_prompt = (
            "You are DevPilot Critic. Verify whether the gathered MCP tool evidence is sufficient "
            "and grounded to accurately answer the user's request.\n"
            "Return ONLY a JSON object:\n"
            '{"verdict": "pass" | "retry", "feedback": "short Chinese critique or missing check"}\n'
            "Criteria:\n"
            "- Return 'pass' if all specific files, symbols, error codes, numeric thresholds, or refusal reasons needed to answer the question are already verified in the tool outputs (or the user rejected a sensitive write).\n"
            "- Return 'retry' ONLY when concrete verifiable repository facts are clearly still missing (for example, found a file path in search_code but haven't read the relevant lines yet, or need to cross-check docs/api_spec.md vs implementation)."
        )
        user_prompt = (
            f"User request:\n{state['user_query']}\n\n"
            f"Executor note:\n{state.get('executor_note') or ''}\n\n"
            f"Gathered Evidence:\n{memory_text}"
        )
        llm_res = await llm_client.chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            json_mode=True,
            max_tokens=300,
        )
        parsed = extract_json_object(llm_res.content)
        verdict = str(parsed.get("verdict") or "pass").lower()
        if verdict not in {"pass", "retry"}:
            verdict = "pass"
        feedback = str(parsed.get("feedback") or "")
        latency_ms = round((time.perf_counter() - started) * 1000, 2)

        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name="critic",
                span_type="llm",
                input_payload={"retries": retries, "obs_count": len(state.get("observations") or [])},
                output_payload={"verdict": verdict, "feedback": feedback},
                prompt_tokens=llm_res.prompt_tokens,
                completion_tokens=llm_res.completion_tokens,
                latency_ms=latency_ms,
            )

        await _emit(
            "critic_result",
            {
                "verdict": verdict,
                "feedback": feedback,
                "retries": retries + (1 if verdict == "retry" else 0),
                "latency_ms": latency_ms,
            },
        )
        return {
            "critic_verdict": verdict,
            "critic_feedback": feedback if verdict == "retry" else "",
            "critic_retries": retries + (1 if verdict == "retry" else 0),
            "ready_for_critic": False,
        }

    def route_after_critic(state: DevPilotState) -> Literal["executor", "synthesizer"]:
        if state.get("critic_verdict") == "retry" and not _is_cancelled():
            return "executor"
        return "synthesizer"

    async def synthesizer_node(state: DevPilotState) -> dict[str, Any]:
        started = time.perf_counter()
        ctx = _ctx()
        await _emit("node_start", {"node": "synthesizer", "label": "生成回答 (Synthesizer)"})

        if _is_cancelled():
            return {"final_answer": "本次任务已被用户主动中断。", "terminated_reason": "cancelled"}

        memory_text = format_working_memory(
            state.get("compressed_digest") or "",
            list(state.get("observations") or []),
        )
        system_prompt = (
            "You are DevPilot, a pragmatic senior engineering assistant.\n"
            "Answer in clear, structured Chinese based strictly on the verified MCP tool outputs.\n"
            "Rules:\n"
            "1. Cite exact file paths, function/class names, line numbers, error codes, and config constants you actually observed.\n"
            "2. NEVER fabricate files, metrics, or test outcomes that do not appear in tool outputs.\n"
            "3. If a request attempted path escape, SSRF, disallowed command, or asked about something not present in the repository, clearly state the refusal/gap.\n"
            "4. If the user rejected a sensitive write/command approval, respect that and present the recommended diff/steps without claiming the change was applied."
        )
        user_prompt = (
            f"Conversation history:\n{_format_history(state.get('chat_history'))}\n\n"
            f"User request:\n{state['user_query']}\n\n"
            f"Verified Evidence:\n{memory_text}"
        )

        full_text = ""
        prompt_tokens = 0
        completion_tokens = 0
        async for chunk in llm_client.stream_chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=1600,
        ):
            if _is_cancelled():
                break
            if chunk["type"] == "token":
                if ctx and ctx.tracer:
                    ctx.tracer.mark_ttft()
                await _emit("answer_delta", {"delta": chunk["text"]})
            elif chunk["type"] == "done":
                full_text = chunk["full_text"]
                prompt_tokens = int(chunk.get("prompt_tokens", 0))
                completion_tokens = int(chunk.get("completion_tokens", 0))

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        if ctx and ctx.tracer:
            await ctx.tracer.record_span(
                name="synthesizer",
                span_type="llm",
                input_payload={"query": state["user_query"]},
                output_payload={"answer_chars": len(full_text)},
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
            )

        return {
            "final_answer": full_text,
            "terminated_reason": state.get("terminated_reason") or "completed",
        }

    # Assemble StateGraph
    graph = StateGraph(DevPilotState)
    graph.add_node("planner", planner_node)
    graph.add_node("executor", executor_node)
    graph.add_node("approval_gate", approval_gate_node)
    graph.add_node("tool_runner", tool_runner_node)
    graph.add_node("rejection_recorder", rejection_recorder_node)
    graph.add_node("critic", critic_node)
    graph.add_node("synthesizer", synthesizer_node)

    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", route_after_planner, {"executor": "executor", "synthesizer": "synthesizer"})
    graph.add_conditional_edges("executor", route_after_executor, {"approval_gate": "approval_gate", "critic": "critic"})
    graph.add_conditional_edges(
        "approval_gate",
        lambda s: "tool_runner" if (s.get("approval_decision") or {}).get("approved") else "rejection_recorder",
        {"tool_runner": "tool_runner", "rejection_recorder": "rejection_recorder"},
    )
    graph.add_edge("tool_runner", "executor")
    graph.add_edge("rejection_recorder", "executor")
    graph.add_conditional_edges("critic", route_after_critic, {"executor": "executor", "synthesizer": "synthesizer"})
    graph.add_edge("synthesizer", END)

    return graph.compile(checkpointer=checkpointer)
