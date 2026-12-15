"use client";

import React, { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  CheckCircle2,
  XCircle,
  Wrench,
  Cpu,
  ShieldAlert,
  Sparkles,
  Minimize2,
  ListChecks,
} from "lucide-react";
import type { TrajectoryEvent } from "@/lib/types";

interface Props {
  events: TrajectoryEvent[];
  defaultOpen?: boolean;
  isLive?: boolean;
}

export function TrajectoryPanel({
  events,
  defaultOpen = true,
  isLive = false,
}: Props) {
  const [open, setOpen] = useState(defaultOpen);
  const [expandedTools, setExpandedTools] = useState<Record<number, boolean>>({});

  if (!events || events.length === 0) return null;

  const toolCalls = events.filter((e) => e.type === "tool_result").length;
  const savedTokens = events.reduce(
    (acc, e) => (e.type === "context_compressed" ? acc + (e.saved_tokens || 0) : acc),
    0
  );

  return (
    <div className="mb-3 rounded-xl border border-slate-200 bg-slate-50/80 text-xs">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between px-3.5 py-2.5 text-left font-medium text-slate-700 hover:bg-slate-100/70"
      >
        <div className="flex items-center gap-2">
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 text-slate-500" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-slate-500" />
          )}
          <Cpu className="h-3.5 w-3.5 text-sky-700" />
          <span>Agent 执行轨迹</span>
          {isLive && (
            <span className="inline-flex items-center gap-1 rounded-full bg-sky-100 px-2 py-0.5 text-[11px] font-medium text-sky-800">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-sky-600" />
              运行中
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 text-[11px] text-slate-500">
          <span>{toolCalls} 次 MCP 调用</span>
          {savedTokens > 0 && (
            <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
              压缩省 {savedTokens} tok
            </span>
          )}
        </div>
      </button>

      {open && (
        <div className="space-y-2 border-t border-slate-200 px-3.5 py-3">
          {events.map((ev, idx) => {
            if (ev.type === "plan_created" && ev.plan) {
              return (
                <div
                  key={idx}
                  className="rounded-lg border border-sky-200/80 bg-white p-2.5"
                >
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 font-semibold text-sky-900">
                      <ListChecks className="h-3.5 w-3.5" />
                      Planner 规划 · {ev.plan.complexity}
                    </span>
                    {ev.latency_ms !== undefined && (
                      <span className="font-mono text-[11px] text-slate-400">
                        {Math.round(ev.latency_ms)}ms
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-slate-700">{ev.plan.goal}</p>
                  <ol className="mt-1.5 space-y-1 pl-4 text-slate-600 list-decimal">
                    {ev.plan.steps.map((s) => (
                      <li key={s.id}>
                        <span>{s.title}</span>
                        {s.tool_hint && s.tool_hint !== "none" && (
                          <code className="ml-1.5 rounded bg-slate-100 px-1 py-0.5 font-mono text-[10px] text-sky-800">
                            {s.tool_hint}
                          </code>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              );
            }

            if (ev.type === "executor_thought") {
              return (
                <div
                  key={idx}
                  className="flex items-start gap-2 rounded-lg border border-slate-200/70 bg-white px-2.5 py-2"
                >
                  <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between">
                      <span className="font-medium text-slate-800">
                        Executor Step {ev.step ?? ""}
                        {ev.tool_name ? ` → ${ev.tool_name}` : " → 进入验收"}
                      </span>
                      {ev.latency_ms !== undefined && (
                        <span className="font-mono text-[11px] text-slate-400">
                          {Math.round(ev.latency_ms)}ms
                        </span>
                      )}
                    </div>
                    {ev.thought && (
                      <p className="mt-0.5 text-slate-600">{ev.thought}</p>
                    )}
                    {ev.arguments && Object.keys(ev.arguments).length > 0 && (
                      <pre className="mt-1.5 overflow-x-auto rounded bg-slate-900 p-2 font-mono text-[11px] text-slate-200">
                        {JSON.stringify(ev.arguments, null, 2)}
                      </pre>
                    )}
                  </div>
                </div>
              );
            }

            if (ev.type === "tool_result") {
              const isExpanded = !!expandedTools[idx];
              return (
                <div
                  key={idx}
                  className="rounded-lg border border-slate-200 bg-white p-2.5"
                >
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedTools((prev) => ({ ...prev, [idx]: !prev[idx] }))
                    }
                    className="flex w-full items-center justify-between text-left"
                  >
                    <div className="flex items-center gap-1.5">
                      {ev.ok ? (
                        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                      ) : (
                        <XCircle className="h-3.5 w-3.5 text-red-600" />
                      )}
                      <Wrench className="h-3 w-3 text-slate-500" />
                      <span className="font-mono font-semibold text-slate-800">
                        {ev.tool_name}
                      </span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        MCP:{ev.server_name}
                      </span>
                    </div>
                    <div className="flex items-center gap-2 text-[11px] text-slate-400">
                      {ev.latency_ms !== undefined && (
                        <span className="font-mono">{Math.round(ev.latency_ms)}ms</span>
                      )}
                      <span>{isExpanded ? "收起结果" : "查看输出"}</span>
                    </div>
                  </button>
                  {isExpanded && ev.output_preview && (
                    <pre className="mt-2 max-h-56 overflow-auto rounded bg-slate-900 p-2.5 font-mono text-[11px] text-slate-200 whitespace-pre-wrap">
                      {ev.output_preview}
                    </pre>
                  )}
                </div>
              );
            }

            if (ev.type === "context_compressed") {
              return (
                <div
                  key={idx}
                  className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-2.5 py-1.5 text-emerald-800"
                >
                  <Minimize2 className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    上下文摘要压缩触发：本次节省约{" "}
                    <strong>{ev.saved_tokens}</strong> tokens（累计省{" "}
                    {ev.total_saved_tokens} tokens），保留最近 {ev.kept_recent} 条完整证据
                  </span>
                </div>
              );
            }

            if (ev.type === "guardrail_triggered") {
              return (
                <div
                  key={idx}
                  className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-amber-900"
                >
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                  <span>{ev.message}</span>
                </div>
              );
            }

            if (ev.type === "approval_resolved") {
              return (
                <div
                  key={idx}
                  className={`flex items-center gap-2 rounded-lg border px-2.5 py-1.5 ${
                    ev.approved
                      ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                      : "border-red-200 bg-red-50 text-red-800"
                  }`}
                >
                  {ev.approved ? (
                    <CheckCircle2 className="h-3.5 w-3.5" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5" />
                  )}
                  <span>
                    HITL 审批完成：用户{ev.approved ? "批准" : "拒绝"}执行{" "}
                    <code className="font-mono">{ev.tool_name}</code>
                    {ev.comment ? `（备注：${ev.comment}）` : ""}
                  </span>
                </div>
              );
            }

            if (ev.type === "critic_result") {
              return (
                <div
                  key={idx}
                  className="flex items-center justify-between rounded-lg border border-slate-200 bg-white px-2.5 py-1.5"
                >
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                        ev.verdict === "pass"
                          ? "bg-emerald-100 text-emerald-800"
                          : ev.verdict === "retry"
                          ? "bg-amber-100 text-amber-800"
                          : "bg-slate-200 text-slate-700"
                      }`}
                    >
                      Critic: {ev.verdict}
                    </span>
                    <span className="text-slate-600">
                      {ev.feedback || "证据验收通过"}
                    </span>
                  </div>
                  {ev.latency_ms !== undefined && (
                    <span className="font-mono text-[11px] text-slate-400">
                      {Math.round(ev.latency_ms)}ms
                    </span>
                  )}
                </div>
              );
            }

            return null;
          })}
        </div>
      )}
    </div>
  );
}
