"use client";

import React, { useEffect, useState } from "react";
import {
  Activity,
  FolderCode,
  RefreshCw,
  FileCode2,
  Clock,
  Coins,
  Zap,
  Layers,
} from "lucide-react";
import { api } from "@/lib/api";
import type {
  ObsSpanRow,
  ObsSummary,
  ObsTraceRow,
  SandboxFileItem,
} from "@/lib/types";

interface Props {
  refreshSignal: number;
  selectedTraceId?: string | null;
}

export function InspectorPanel({ refreshSignal, selectedTraceId }: Props) {
  const [tab, setTab] = useState<"obs" | "sandbox">("obs");
  const [summary, setSummary] = useState<ObsSummary | null>(null);
  const [traces, setTraces] = useState<ObsTraceRow[]>([]);
  const [activeTraceId, setActiveTraceId] = useState<string | null>(null);
  const [spans, setSpans] = useState<ObsSpanRow[]>([]);
  const [files, setFiles] = useState<SandboxFileItem[]>([]);
  const [activeFile, setActiveFile] = useState<string>("app/pricing.py");
  const [fileContent, setFileContent] = useState<string>("");
  const [loading, setLoading] = useState(false);

  async function loadObs() {
    setLoading(true);
    try {
      const [sumRes, trRes] = await Promise.all([
        api.obsSummary(),
        api.obsTraces(15),
      ]);
      setSummary(sumRes.summary);
      setTraces(trRes.traces);
      const targetId =
        selectedTraceId || activeTraceId || trRes.traces[0]?.id || null;
      if (targetId) {
        setActiveTraceId(targetId);
        const detail = await api.obsTraceDetail(targetId);
        setSpans(detail.spans);
      }
    } catch {
      // ignore transient errors
    } finally {
      setLoading(false);
    }
  }

  async function loadSandbox(fileToRead?: string) {
    setLoading(true);
    try {
      const res = await api.sandboxFiles();
      setFiles(res.files);
      const target = fileToRead || activeFile || res.files[0]?.path;
      if (target) {
        setActiveFile(target);
        const contentRes = await api.sandboxFile(target);
        setFileContent(contentRes.content);
      }
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (tab === "obs") {
      loadObs();
    } else {
      loadSandbox();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, refreshSignal, selectedTraceId]);

  async function selectTrace(id: string) {
    setActiveTraceId(id);
    try {
      const detail = await api.obsTraceDetail(id);
      setSpans(detail.spans);
    } catch {
      setSpans([]);
    }
  }

  async function openFile(path: string) {
    setActiveFile(path);
    try {
      const res = await api.sandboxFile(path);
      setFileContent(res.content);
    } catch (e) {
      setFileContent(e instanceof Error ? e.message : "读取失败");
    }
  }

  const maxSpanLatency = Math.max(
    1,
    ...spans.map((s) => Number(s.latency_ms) || 1)
  );

  return (
    <aside className="flex h-full w-96 shrink-0 flex-col border-l border-slate-200 bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2.5">
        <div className="flex rounded-lg bg-slate-100 p-0.5 text-xs font-medium">
          <button
            type="button"
            onClick={() => setTab("obs")}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition ${
              tab === "obs"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Activity className="h-3.5 w-3.5 text-sky-700" />
            全链路观测
          </button>
          <button
            type="button"
            onClick={() => setTab("sandbox")}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 transition ${
              tab === "sandbox"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <FolderCode className="h-3.5 w-3.5 text-sky-700" />
            沙箱代码仓
          </button>
        </div>
        <button
          type="button"
          onClick={() => (tab === "obs" ? loadObs() : loadSandbox())}
          title="刷新数据"
          className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
        </button>
      </div>

      {tab === "obs" ? (
        <div className="flex-1 overflow-y-auto p-3 space-y-3 text-xs">
          {summary && (
            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                <div className="flex items-center gap-1 text-[11px] text-slate-500">
                  <Layers className="h-3 w-3" /> 总 Traces
                </div>
                <div className="mt-1 font-mono text-base font-semibold text-slate-900">
                  {summary.total_traces}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                <div className="flex items-center gap-1 text-[11px] text-slate-500">
                  <Zap className="h-3 w-3" /> 平均 TTFT
                </div>
                <div className="mt-1 font-mono text-base font-semibold text-slate-900">
                  {summary.avg_ttft_ms
                    ? `${(summary.avg_ttft_ms / 1000).toFixed(2)}s`
                    : "--"}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                <div className="flex items-center gap-1 text-[11px] text-slate-500">
                  <Clock className="h-3 w-3" /> 累计 / 省 Token
                </div>
                <div className="mt-1 font-mono text-sm font-semibold text-slate-900">
                  {summary.total_tokens.toLocaleString()}{" "}
                  <span className="text-[11px] text-emerald-700">
                    (-{summary.total_saved_tokens})
                  </span>
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                <div className="flex items-center gap-1 text-[11px] text-slate-500">
                  <Coins className="h-3 w-3" /> 估算费用
                </div>
                <div className="mt-1 font-mono text-base font-semibold text-slate-900">
                  ${Number(summary.total_cost_usd || 0).toFixed(4)}
                </div>
              </div>
            </div>
          )}

          <div>
            <h4 className="mb-1.5 font-semibold text-slate-700">
              最近运行 Trace（Langfuse SDK + PG 双写）
            </h4>
            <div className="space-y-1.5 max-h-44 overflow-y-auto pr-1">
              {traces.length === 0 ? (
                <div className="rounded-lg border border-dashed border-slate-200 p-3 text-center text-slate-400">
                  暂无运行记录，发起一次对话后自动采集
                </div>
              ) : (
                traces.map((tr) => (
                  <button
                    key={tr.id}
                    type="button"
                    onClick={() => selectTrace(tr.id)}
                    className={`w-full rounded-lg border p-2 text-left transition ${
                      activeTraceId === tr.id
                        ? "border-sky-400 bg-sky-50/60"
                        : "border-slate-200 bg-white hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium text-slate-800">
                        {tr.input_text}
                      </span>
                      <span
                        className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] ${
                          tr.status === "completed"
                            ? "bg-emerald-100 text-emerald-800"
                            : tr.status === "awaiting_approval"
                            ? "bg-amber-100 text-amber-800"
                            : "bg-slate-100 text-slate-600"
                        }`}
                      >
                        {tr.status}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-slate-500">
                      <span>{tr.total_tokens} tok</span>
                      <span>{(tr.latency_ms / 1000).toFixed(2)}s</span>
                      <span>${Number(tr.estimated_cost_usd).toFixed(5)}</span>
                    </div>
                  </button>
                ))
              )}
            </div>
          </div>

          {spans.length > 0 && (
            <div>
              <h4 className="mb-1.5 font-semibold text-slate-700">
                Span 耗时瀑布 ({spans.length})
              </h4>
              <div className="space-y-1.5">
                {spans.map((sp) => {
                  const pct = Math.max(
                    6,
                    Math.min(100, (Number(sp.latency_ms) / maxSpanLatency) * 100)
                  );
                  const barColor =
                    sp.span_type === "llm"
                      ? "bg-sky-600"
                      : sp.span_type === "tool"
                      ? "bg-indigo-600"
                      : sp.span_type === "hitl"
                      ? "bg-amber-500"
                      : "bg-emerald-600";
                  return (
                    <div
                      key={sp.id}
                      className="rounded-lg border border-slate-200 bg-slate-50/70 p-2"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-mono font-medium text-slate-800">
                          {sp.name}
                        </span>
                        <span className="font-mono text-[10px] text-slate-500">
                          {Math.round(sp.latency_ms)}ms
                          {sp.prompt_tokens + sp.completion_tokens > 0
                            ? ` · ${sp.prompt_tokens + sp.completion_tokens}t`
                            : ""}
                        </span>
                      </div>
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                        <div
                          className={`h-full rounded-full ${barColor}`}
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden text-xs">
          <div className="max-h-44 overflow-y-auto border-b border-slate-200 p-2 space-y-0.5">
            {files.map((f) => (
              <button
                key={f.path}
                type="button"
                onClick={() => openFile(f.path)}
                className={`flex w-full items-center justify-between rounded-md px-2 py-1 text-left font-mono transition ${
                  activeFile === f.path
                    ? "bg-sky-50 font-semibold text-sky-900"
                    : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                <span className="flex items-center gap-1.5 truncate">
                  <FileCode2 className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                  {f.path}
                </span>
                <span className="text-[10px] text-slate-400">
                  {f.size_bytes}B
                </span>
              </button>
            ))}
          </div>
          <div className="flex-1 overflow-auto bg-slate-950 p-3 font-mono text-[11px] leading-relaxed text-slate-200">
            <div className="mb-2 border-b border-slate-800 pb-1 text-sky-400">
              sandbox_repo/{activeFile}
            </div>
            <pre className="whitespace-pre">
              {fileContent
                .split("\n")
                .map((line, i) => `${String(i + 1).padStart(3, " ")} | ${line}`)
                .join("\n")}
            </pre>
          </div>
        </div>
      )}
    </aside>
  );
}
