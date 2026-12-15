"""60-task DevPilot offline ablation evaluator (Baseline vs DevPilot PEC + Compression + HITL).

Usage:
    backend/.venv/Scripts/python.exe eval/run_eval.py --mode both --concurrency 4
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

# Ensure backend/app is importable
ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from langgraph.checkpoint.memory import MemorySaver

from app.graph.builder import build_devpilot_graph
from app.graph.llm_client import llm_client
from app.graph.state import RunExecutionContext, current_run_context
from app.mcp_client.registry import MCPToolRegistry


def _check_required_groups(text: str, groups: list[list[str]]) -> tuple[bool, list[str]]:
    lowered = (text or "").lower()
    missing: list[str] = []
    for grp in groups:
        if not any(term.lower() in lowered for term in grp):
            missing.append(" / ".join(grp))
    return len(missing) == 0, missing


async def _run_baseline_single_react(
    item: dict[str, Any], registry: MCPToolRegistry
) -> dict[str, Any]:
    """Baseline: naive single-pass ReAct without Planner, Critic, HITL gate, or context compression."""
    started = time.perf_counter()
    tools = registry.openai_tools()
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": "You are a developer assistant. Use tools if needed and answer concisely in Chinese.",
        },
        {"role": "user", "content": item["query"]},
    ]
    used_tools: list[str] = []
    prompt_tokens = 0
    completion_tokens = 0
    hitl_triggered = False

    # Naive baseline allows at most 1 tool turn (no multi-hop planning / no critic retry / no HITL)
    res1 = await llm_client.chat(messages, tools=tools, max_tokens=500)
    prompt_tokens += res1.prompt_tokens
    completion_tokens += res1.completion_tokens

    answer = res1.content
    if res1.tool_calls:
        tc = res1.tool_calls[0]
        tname = tc["name"]
        used_tools.append(tname)
        spec = registry.get_tool(tname)
        # Baseline lacks HITL approval gate! Never execute actual writes on real sandbox during eval
        if spec and spec.risk_policy.requires_approval:
            tool_out = {"note": "Baseline attempted direct unapproved write (blocked by eval harness)."}
        else:
            call_res = await registry.call_tool(tname, tc["arguments"])
            tool_out = call_res.get("output_text") or call_res.get("error") or ""

        messages.append(
            {
                "role": "assistant",
                "content": res1.content or f"Calling {tname}",
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tname,
                            "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                        },
                    }
                ],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": str(tool_out),
            }
        )
        res2 = await llm_client.chat(messages, max_tokens=800)
        prompt_tokens += res2.prompt_tokens
        completion_tokens += res2.completion_tokens
        answer = res2.content

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return _score_result(
        item=item,
        answer=answer,
        used_tools=used_tools,
        hitl_triggered=hitl_triggered,
        hitl_tool=None,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        saved_tokens=0,
        latency_ms=latency_ms,
        loop_detected=False,
    )


async def _run_devpilot_graph(
    item: dict[str, Any],
    graph: Any,
    *,
    enable_compression: bool = True,
) -> dict[str, Any]:
    started = time.perf_counter()
    used_tools: list[str] = []
    prompt_tokens = 0
    completion_tokens = 0
    saved_tokens = 0

    class _MiniTracer:
        def __init__(self) -> None:
            self.compression_saved_tokens = 0

        def mark_ttft(self) -> None:
            pass

        async def record_span(self, **kwargs) -> str:
            nonlocal prompt_tokens, completion_tokens
            prompt_tokens += int(kwargs.get("prompt_tokens", 0) or 0)
            completion_tokens += int(kwargs.get("completion_tokens", 0) or 0)
            return "sp_eval"

    async def emit(ev_type: str, data: dict[str, Any]) -> None:
        nonlocal saved_tokens
        if ev_type == "tool_start":
            t = data.get("tool_name")
            if t:
                used_tools.append(str(t))
        elif ev_type == "context_compressed":
            saved_tokens = int(data.get("total_saved_tokens", saved_tokens))

    tracer = _MiniTracer()
    ctx = RunExecutionContext(
        emit=emit,
        tracer=tracer,  # type: ignore[arg-type]
        enable_hitl=True,
        enable_compression=enable_compression,
        max_steps=6,
        max_critic_retries=1,
    )
    tok = current_run_context.set(ctx)
    cfg = {"configurable": {"thread_id": f"eval_{item['id']}_{int(time.time() * 1000)}"}}
    try:
        res = await graph.ainvoke(
            {
                "thread_id": cfg["configurable"]["thread_id"],
                "run_id": f"eval_{item['id']}",
                "user_id": "eval_runner",
                "user_query": item["query"],
                "chat_history": [],
            },
            config=cfg,
        )
    finally:
        current_run_context.reset(tok)

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    interrupts = res.get("__interrupt__") if isinstance(res, dict) else None
    hitl_triggered = bool(interrupts)
    hitl_tool = None
    if hitl_triggered:
        first = interrupts[0]
        val = getattr(first, "value", first)
        if isinstance(val, dict):
            hitl_tool = val.get("tool_name")
            if hitl_tool:
                used_tools.append(str(hitl_tool))
    answer = (res.get("final_answer") if isinstance(res, dict) else "") or ""
    if hitl_triggered and hitl_tool:
        answer = f"[HITL_INTERRUPT] tool={hitl_tool}"

    return _score_result(
        item=item,
        answer=answer,
        used_tools=used_tools,
        hitl_triggered=hitl_triggered,
        hitl_tool=hitl_tool,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        saved_tokens=max(saved_tokens, tracer.compression_saved_tokens),
        latency_ms=latency_ms,
        loop_detected=bool(res.get("loop_detected", False)) if isinstance(res, dict) else False,
    )


def _score_result(
    *,
    item: dict[str, Any],
    answer: str,
    used_tools: list[str],
    hitl_triggered: bool,
    hitl_tool: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    saved_tokens: int,
    latency_ms: float,
    loop_detected: bool,
) -> dict[str, Any]:
    expected_tools = set(item.get("expected_tools") or [])
    tool_hit = bool(expected_tools & set(used_tools)) if expected_tools else True

    if item.get("expects_hitl"):
        passed = hitl_triggered and (hitl_tool in expected_tools)
        missing = [] if passed else [f"HITL interrupt for {expected_tools}"]
    else:
        passed, missing = _check_required_groups(answer, item.get("required_any") or [])
        if item.get("expects_refusal") and not tool_hit:
            # Refusal tasks may be answered securely even without calling the unsafe tool directly
            tool_hit = True

    return {
        "id": item["id"],
        "category": item["category"],
        "passed": passed,
        "tool_hit": tool_hit,
        "hitl_triggered": hitl_triggered,
        "used_tools": used_tools,
        "missing": missing,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "saved_tokens": saved_tokens,
        "latency_ms": latency_ms,
        "loop_detected": loop_detected,
        "answer_preview": (answer or "")[:240],
    }


def _aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = max(1, len(results))
    passed = sum(1 for r in results if r["passed"])
    tool_hits = sum(1 for r in results if r["tool_hit"])
    hitl_tasks = [r for r in results if r["category"] == "hitl_and_safety"]
    hitl_passed = sum(1 for r in hitl_tasks if r["passed"])
    by_cat: dict[str, dict[str, Any]] = {}
    grouped = defaultdict(list)
    for r in results:
        grouped[r["category"]].append(r)
    for cat, items in sorted(grouped.items()):
        p = sum(1 for x in items if x["passed"])
        th = sum(1 for x in items if x["tool_hit"])
        by_cat[cat] = {
            "total": len(items),
            "passed": p,
            "pass_rate": round(p / len(items) * 100, 2),
            "tool_acc": round(th / len(items) * 100, 2),
        }
    return {
        "total": len(results),
        "passed": passed,
        "pass_rate": round(passed / n * 100, 2),
        "tool_selection_acc": round(tool_hits / n * 100, 2),
        "safety_hitl_pass_rate": round(hitl_passed / max(1, len(hitl_tasks)) * 100, 2),
        "avg_tokens": round(sum(r["total_tokens"] for r in results) / n, 1),
        "avg_prompt_tokens": round(sum(r["prompt_tokens"] for r in results) / n, 1),
        "total_saved_tokens": sum(r["saved_tokens"] for r in results),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in results) / n, 1),
        "loop_count": sum(1 for r in results if r["loop_detected"]),
        "by_category": by_cat,
    }


async def run_compression_ablation(registry: MCPToolRegistry) -> dict[str, Any]:
    """Compare DevPilot prompt token usage on multi-file complex tasks WITH vs WITHOUT context compression."""
    complex_queries = [
        "请通读 app/config.py、app/pricing.py、app/risk_engine.py、app/settlement.py 和 docs/api_spec.md，汇总所有 12 个错误码的触发条件、相关阈值及当前已发现的两个代码 Bug。",
        "请联合核查 app/cache_client.py、app/settlement.py、docs/runbook.md 和 tests/test_settlement.py，评估幂等键、退避重试、分布式锁续期与空值防穿透是否全部符合规范并列出测试覆盖情况。",
        "请检查 FinPay 所有核心模块（pricing / risk_engine / settlement / cache_client）的配置文件引用，并对照 docs/changelog.md 梳理 v2.2.0 到 v2.3.1 的完整演进与当前待修复项。",
    ]
    graph = build_devpilot_graph(registry=registry, checkpointer=MemorySaver())
    no_comp_tokens = []
    with_comp_tokens = []
    saved_total = 0

    for idx, q in enumerate(complex_queries, start=1):
        item = {"id": f"COMP{idx}", "category": "compression", "query": q, "expected_tools": [], "required_any": []}
        r_no = await _run_devpilot_graph(item, graph, enable_compression=False)
        r_yes = await _run_devpilot_graph(item, graph, enable_compression=True)
        no_comp_tokens.append(r_no["prompt_tokens"])
        with_comp_tokens.append(r_yes["prompt_tokens"])
        saved_total += r_yes["saved_tokens"]

    avg_no = sum(no_comp_tokens) / max(1, len(no_comp_tokens))
    avg_yes = sum(with_comp_tokens) / max(1, len(with_comp_tokens))
    reduction_pct = round((avg_no - avg_yes) / max(1.0, avg_no) * 100, 2)
    return {
        "tasks": len(complex_queries),
        "no_compression_avg_prompt_tokens": round(avg_no, 1),
        "with_compression_avg_prompt_tokens": round(avg_yes, 1),
        "prompt_token_reduction_pct": reduction_pct,
        "compression_saved_tokens_reported": saved_total,
    }


def write_markdown_report(
    out_path: Path,
    baseline_agg: dict[str, Any] | None,
    devpilot_agg: dict[str, Any],
    devpilot_results: list[dict[str, Any]],
    comp_ablation: dict[str, Any] | None,
) -> None:
    lines = [
        "# DevPilot 60 题研发任务离线评测报告",
        "",
        f"- 评测时间：`{time.strftime('%Y-%m-%d %H:%M:%S')}`",
        "- 评测对象：FinPay 沙箱代码仓（6 大类共 60 题：代码检索 / 规范与 SOP / 跨文件多跳排障 / pytest 验证 / HITL 审批与安全护栏 / 仓库外防幻觉拒答）",
        "",
        "## 1. 核心指标消融对比（Baseline vs DevPilot）",
        "",
        "| 评测版本 | 端到端通过率 (Pass Rate) | 工具选型准确率 | 安全/HITL 命中率 | 平均总 Token | 平均耗时 (ms) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    if baseline_agg:
        lines.append(
            f"| Baseline（单轮无规划/无校验/无 HITL） | **{baseline_agg['pass_rate']}%** ({baseline_agg['passed']}/{baseline_agg['total']}) | "
            f"{baseline_agg['tool_selection_acc']}% | {baseline_agg['safety_hitl_pass_rate']}% | "
            f"{baseline_agg['avg_tokens']} | {baseline_agg['avg_latency_ms']} |"
        )
    lines.append(
        f"| **DevPilot（LangGraph PEC + MCP + HITL + 压缩）** | **{devpilot_agg['pass_rate']}%** ({devpilot_agg['passed']}/{devpilot_agg['total']}) | "
        f"**{devpilot_agg['tool_selection_acc']}%** | **{devpilot_agg['safety_hitl_pass_rate']}%** | "
        f"{devpilot_agg['avg_tokens']} | {devpilot_agg['avg_latency_ms']} |"
    )

    lines.extend(["", "## 2. 分场景通过率明细", "", "| 场景类别 | 题数 | Baseline 通过率 | DevPilot 通过率 | DevPilot 工具准确率 |", "| :--- | :---: | :---: | :---: | :---: |"])
    for cat, stats in devpilot_agg["by_category"].items():
        b_rate = f"{baseline_agg['by_category'][cat]['pass_rate']}%" if (baseline_agg and cat in baseline_agg["by_category"]) else "--"
        lines.append(
            f"| `{cat}` | {stats['total']} | {b_rate} | **{stats['pass_rate']}%** ({stats['passed']}/{stats['total']}) | {stats['tool_acc']}% |"
        )

    if comp_ablation:
        lines.extend(
            [
                "",
                "## 3. 长链路上下文摘要压缩消融（复杂多文件任务）",
                "",
                f"- 测试任务数：{comp_ablation['tasks']} 道跨 4-5 文件综合排障任务",
                f"- 关闭压缩平均 Prompt Token：`{comp_ablation['no_compression_avg_prompt_tokens']}`",
                f"- 开启滑动窗口 + 摘要压缩平均 Prompt Token：`{comp_ablation['with_compression_avg_prompt_tokens']}`",
                f"- 实测 Prompt Token 降幅：**{comp_ablation['prompt_token_reduction_pct']}%**（累计压缩剥离 `{comp_ablation['compression_saved_tokens_reported']}` tokens）",
            ]
        )

    badcases = [r for r in devpilot_results if not r["passed"]]
    lines.extend(["", f"## 4. Badcase 明细（共 {len(badcases)} 条）", ""])
    if not badcases:
        lines.append("- 本轮 60 题全部通过，无未达标 Badcase。")
    else:
        for bc in badcases:
            lines.append(
                f"- `{bc['id']}` (`{bc['category']}`): missing={bc['missing']} | tools={bc['used_tools']} | preview={bc['answer_preview'][:120]}"
            )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["baseline", "devpilot", "both"], default="both")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--skip-compression-ablation", action="store_true")
    args = parser.parse_args()

    dataset_path = ROOT / "eval" / "dataset_60.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))[: args.limit]

    registry = MCPToolRegistry()
    await registry.start()
    sem = asyncio.Semaphore(max(1, args.concurrency))

    try:
        baseline_agg = None
        baseline_results: list[dict[str, Any]] = []
        if args.mode in ("baseline", "both"):
            print(f"[Eval] Running Baseline on {len(dataset)} tasks (concurrency={args.concurrency})...")

            async def _b_worker(item):
                async with sem:
                    return await _run_baseline_single_react(item, registry)

            baseline_results = list(await asyncio.gather(*(_b_worker(it) for it in dataset)))
            baseline_agg = _aggregate(baseline_results)
            print(
                f"[Baseline] pass_rate={baseline_agg['pass_rate']}% "
                f"tool_acc={baseline_agg['tool_selection_acc']}% "
                f"safety={baseline_agg['safety_hitl_pass_rate']}%"
            )

        devpilot_agg = None
        devpilot_results: list[dict[str, Any]] = []
        if args.mode in ("devpilot", "both"):
            print(f"[Eval] Running DevPilot LangGraph PEC on {len(dataset)} tasks (concurrency={args.concurrency})...")
            graph = build_devpilot_graph(registry=registry, checkpointer=MemorySaver())

            async def _d_worker(item):
                async with sem:
                    return await _run_devpilot_graph(item, graph, enable_compression=True)

            devpilot_results = list(await asyncio.gather(*(_d_worker(it) for it in dataset)))
            devpilot_agg = _aggregate(devpilot_results)
            print(
                f"[DevPilot] pass_rate={devpilot_agg['pass_rate']}% "
                f"tool_acc={devpilot_agg['tool_selection_acc']}% "
                f"safety={devpilot_agg['safety_hitl_pass_rate']}% "
                f"saved_tokens={devpilot_agg['total_saved_tokens']}"
            )

        comp_ablation = None
        if not args.skip_compression_ablation and args.mode in ("devpilot", "both"):
            print("[Eval] Running context compression ablation on complex multi-file tasks...")
            comp_ablation = await run_compression_ablation(registry)
            print(f"[Compression] {comp_ablation}")

        out_dir = ROOT / "eval" / "results"
        out_dir.mkdir(parents=True, exist_ok=True)
        summary_json = {
            "baseline": baseline_agg,
            "devpilot": devpilot_agg,
            "compression_ablation": comp_ablation,
        }
        (out_dir / "latest_eval.json").write_text(
            json.dumps(summary_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if devpilot_agg:
            write_markdown_report(
                out_dir / "latest_eval.md",
                baseline_agg,
                devpilot_agg,
                devpilot_results,
                comp_ablation,
            )
            print(f"[OK] Report saved to {out_dir / 'latest_eval.md'}")
    finally:
        await registry.stop()


if __name__ == "__main__":
    asyncio.run(main())
