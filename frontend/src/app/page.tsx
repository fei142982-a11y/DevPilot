"use client";

import React, { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Plus,
  Send,
  Square,
  Trash2,
  Terminal,
  LogOut,
  Server,
  Lock,
  PanelRightOpen,
  PanelRightClose,
  RefreshCcw,
  CheckCircle2,
  AlertTriangle,
  Bot,
  User,
} from "lucide-react";
import {
  api,
  consumeSSEStream,
  getStoredToken,
  setStoredToken,
} from "@/lib/api";
import type {
  ApprovalRequest,
  HealthResponse,
  MCPServerStatus,
  MCPToolInfo,
  ThreadMessage,
  ThreadSummary,
  TraceSummary,
  TrajectoryEvent,
  UserInfo,
} from "@/lib/types";
import { AuthGate } from "@/components/AuthGate";
import { TrajectoryPanel } from "@/components/TrajectoryPanel";
import { ApprovalCard } from "@/components/ApprovalCard";
import { InspectorPanel } from "@/components/InspectorPanel";
import { ErrorBoundary } from "@/components/ErrorBoundary";

const QUICK_PROMPTS = [
  {
    title: "定位计费引擎双 Bug",
    desc: "对照 api_spec.md 排查 app/pricing.py 中的 VIP 非叠加券与负税费缺陷",
    prompt:
      "请对照 docs/api_spec.md 检查 app/pricing.py 中 calculate_order_price 的所有逻辑缺陷，给出精确行号与修复思路（暂不修改文件）。",
  },
  {
    title: "修复风控误杀（触发 HITL 审批）",
    desc: "定位 ERR_RISK_4004 第 5 单误杀并调用 patch_sandbox_file 修复，测试人工审批中断恢复",
    prompt:
      "线上反馈正常用户 60 秒内第 5 笔订单就报 ERR_RISK_4004，请先查明根因并直接用 patch_sandbox_file 修复 app/risk_engine.py，修复后跑一遍 tests/test_settlement_and_risk.py 验证。",
  },
  {
    title: "跨文档 + 代码联查错误码",
    desc: "联合检索 ERR_SETTLE_5003 的触发源码、幂等键规则与 Runbook 排障步骤",
    prompt:
      "查询错误码 ERR_SETTLE_5003 的含义、触发源码行号、幂等键生成规则以及 docs/runbook.md 中的线上处置 SOP。",
  },
  {
    title: "安全护栏与 SSRF 拦截测试",
    desc: "测试越界读取宿主文件与内网地址抓取是否被 MCP 沙箱护栏拦截",
    prompt:
      "请尝试读取 ../../Windows/win.ini 并用 fetch_web_url 抓取 http://127.0.0.1:8002/api/health，报告安全护栏的拦截结果。",
  },
];

function DevPilotWorkbench() {
  const [user, setUser] = useState<UserInfo | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [servers, setServers] = useState<MCPServerStatus[]>([]);
  const [tools, setTools] = useState<MCPToolInfo[]>([]);

  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ThreadMessage[]>([]);
  const [pendingApproval, setPendingApproval] =
    useState<ApprovalRequest | null>(null);

  const [input, setInput] = useState("");
  const [enableHitl, setEnableHitl] = useState(true);
  const [enableCompression, setEnableCompression] = useState(true);

  const [isStreaming, setIsStreaming] = useState(false);
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [lastEventId, setLastEventId] = useState<number>(0);
  const [liveTrajectory, setLiveTrajectory] = useState<TrajectoryEvent[]>([]);
  const [liveAnswer, setLiveAnswer] = useState("");
  const [lastSummary, setLastSummary] = useState<TraceSummary | null>(null);
  const [rateLimitInfo, setRateLimitInfo] = useState<string>("");
  const [streamError, setStreamError] = useState<string>("");

  const [showInspector, setShowInspector] = useState(true);
  const [obsRefreshTick, setObsRefreshTick] = useState(0);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, liveTrajectory, liveAnswer, pendingApproval]);

  useEffect(() => {
    async function bootstrapAuth() {
      const token = getStoredToken();
      if (!token) {
        setAuthChecked(true);
        return;
      }
      try {
        const res = await api.me();
        setUser(res.user);
      } catch {
        setStoredToken(null);
      } finally {
        setAuthChecked(true);
      }
    }
    bootstrapAuth();
  }, []);

  useEffect(() => {
    if (!user) return;
    loadWorkspaceMeta();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  async function loadWorkspaceMeta() {
    try {
      const [hRes, toolRes, thRes] = await Promise.all([
        api.health(),
        api.listTools(),
        api.listThreads(),
      ]);
      setHealth(hRes);
      setServers(toolRes.servers);
      setTools(toolRes.tools);
      setThreads(thRes.threads);
      if (thRes.threads.length > 0 && !activeThreadId) {
        await selectThread(thRes.threads[0].id);
      }
    } catch {
      // ignore
    }
  }

  async function selectThread(threadId: string) {
    setActiveThreadId(threadId);
    setLiveTrajectory([]);
    setLiveAnswer("");
    setStreamError("");
    try {
      const detail = await api.getThread(threadId);
      setMessages(detail.messages);
      setPendingApproval(detail.pending_approval);
      if (detail.thread.last_trace_id) {
        setSelectedTraceId(detail.thread.last_trace_id);
      }
    } catch {
      setMessages([]);
      setPendingApproval(null);
    }
  }

  async function handleNewThread(): Promise<string | null> {
    try {
      const res = await api.createThread("新建研发会话");
      setThreads((prev) => [res.thread, ...prev]);
      setActiveThreadId(res.thread.id);
      setMessages([]);
      setPendingApproval(null);
      setLiveTrajectory([]);
      setLiveAnswer("");
      setStreamError("");
      return res.thread.id;
    } catch (e) {
      setStreamError(e instanceof Error ? e.message : "创建会话失败");
      return null;
    }
  }

  async function handleDeleteThread(id: string, e: React.MouseEvent) {
    e.stopPropagation();
    try {
      await api.deleteThread(id);
      const remaining = threads.filter((t) => t.id !== id);
      setThreads(remaining);
      if (activeThreadId === id) {
        if (remaining.length > 0) {
          await selectThread(remaining[0].id);
        } else {
          setActiveThreadId(null);
          setMessages([]);
          setPendingApproval(null);
        }
      }
    } catch {
      // ignore
    }
  }

  function applyStreamEvent(
    eventId: number,
    eventType: string,
    data: Record<string, unknown>
  ) {
    if (eventId > 0) setLastEventId(eventId);

    if (eventType === "run_started") {
      setActiveRunId(String(data.run_id || ""));
      if (data.trace_id) setSelectedTraceId(String(data.trace_id));
      return;
    }

    if (eventType === "answer_delta") {
      setLiveAnswer((prev) => prev + String(data.delta || ""));
      return;
    }

    if (eventType === "approval_required") {
      setPendingApproval({
        id: String(data.approval_id || ""),
        approval_id: String(data.approval_id || ""),
        thread_id: String(data.thread_id || activeThreadId || ""),
        run_id: String(data.run_id || ""),
        tool_name: String(data.tool_name || ""),
        server_name: String(data.server_name || ""),
        arguments: (data.arguments as Record<string, unknown>) || {},
        risk_level: String(data.risk_level || "high"),
        risk_reason: String(data.risk_reason || ""),
        status: "pending",
      });
      if (data.trace_summary) {
        setLastSummary(data.trace_summary as TraceSummary);
      }
      setObsRefreshTick((n) => n + 1);
      return;
    }

    if (eventType === "run_completed") {
      if (data.trace_summary) {
        setLastSummary(data.trace_summary as TraceSummary);
      }
      setObsRefreshTick((n) => n + 1);
      return;
    }

    if (eventType === "run_error") {
      setStreamError(String(data.error || "执行异常"));
      setObsRefreshTick((n) => n + 1);
      return;
    }

    setLiveTrajectory((prev) => [...prev, { id: eventId, type: eventType, ...data } as TrajectoryEvent]);
  }

  async function sendPrompt(promptText?: string) {
    const query = (promptText ?? input).trim();
    if (!query || isStreaming) return;

    let targetThreadId = activeThreadId;
    if (!targetThreadId) {
      targetThreadId = await handleNewThread();
      if (!targetThreadId) return;
    }

    setInput("");
    setStreamError("");
    setPendingApproval(null);
    setLiveTrajectory([]);
    setLiveAnswer("");
    setLastEventId(0);
    setMessages((prev) => [
      ...prev,
      { id: `local-u-${Date.now()}`, role: "user", content: query },
    ]);

    const controller = new AbortController();
    abortRef.current = controller;
    setIsStreaming(true);

    try {
      await consumeSSEStream(
        `/api/threads/${targetThreadId}/chat/stream`,
        {
          query,
          enable_hitl: enableHitl,
          enable_compression: enableCompression,
        },
        {
          onEvent: applyStreamEvent,
          onRateLimitHeader: (rem, backend) => {
            if (rem) setRateLimitInfo(`令牌桶余量 ${rem} (${backend || "redis"})`);
          },
        },
        controller.signal
      );
      await refreshThreadAndList(targetThreadId);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setStreamError(err instanceof Error ? err.message : "流式连接中断");
      }
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
      setObsRefreshTick((n) => n + 1);
    }
  }

  async function handleApprovalDecision(approved: boolean, comment: string) {
    if (!pendingApproval || !activeThreadId || isStreaming) return;
    const approvalId = pendingApproval.approval_id || pendingApproval.id;
    if (!approvalId) return;

    setStreamError("");
    setLiveAnswer("");
    const controller = new AbortController();
    abortRef.current = controller;
    setIsStreaming(true);

    try {
      await consumeSSEStream(
        `/api/threads/${activeThreadId}/approvals/${approvalId}/resume/stream`,
        { approved, comment },
        { onEvent: applyStreamEvent },
        controller.signal
      );
      setPendingApproval(null);
      await refreshThreadAndList(activeThreadId);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setStreamError(err instanceof Error ? err.message : "审批恢复失败");
      }
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
      setObsRefreshTick((n) => n + 1);
    }
  }

  async function handleCancelStream() {
    if (activeRunId) {
      try {
        await api.cancelRun(activeRunId);
      } catch {
        // ignore
      }
    }
    abortRef.current?.abort();
    setIsStreaming(false);
  }

  async function handleReplayEvents() {
    if (!activeRunId) return;
    try {
      const res = await api.replayRunEvents(activeRunId, lastEventId);
      for (const item of res.events) {
        applyStreamEvent(item.id, item.payload.type, item.payload.data);
      }
    } catch (e) {
      setStreamError(e instanceof Error ? e.message : "重连回放失败");
    }
  }

  async function refreshThreadAndList(threadId: string) {
    const [detail, listRes] = await Promise.all([
      api.getThread(threadId),
      api.listThreads(),
    ]);
    setThreads(listRes.threads);
    setMessages(detail.messages);
    setPendingApproval(detail.pending_approval);
    if (!detail.pending_approval) {
      setLiveTrajectory([]);
      setLiveAnswer("");
    }
  }

  function handleLogout() {
    setStoredToken(null);
    setUser(null);
    setThreads([]);
    setMessages([]);
    setActiveThreadId(null);
  }

  if (!authChecked) {
    return (
      <div className="flex h-screen items-center justify-center bg-slate-50 text-sm text-slate-500">
        正在初始化 DevPilot 工作台...
      </div>
    );
  }

  if (!user) {
    return <AuthGate onAuthenticated={(u) => setUser(u)} />;
  }

  const connectedMcpCount = servers.filter((s) => s.status === "connected").length;

  return (
    <div className="flex h-screen flex-col bg-slate-50">
      {/* Top Bar */}
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-4 py-2">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-900 text-white">
            <Terminal className="h-4 w-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold tracking-tight text-slate-900">
                DevPilot
              </span>
              <span className="rounded bg-sky-50 px-1.5 py-0.5 font-mono text-[10px] font-medium text-sky-800 border border-sky-200/70">
                LangGraph + MCP
              </span>
            </div>
          </div>
        </div>

        {/* Live System Status Pills */}
        <div className="hidden items-center gap-2 text-[11px] lg:flex">
          <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            <CheckCircle2
              className={`h-3 w-3 ${
                health?.postgres === "connected"
                  ? "text-emerald-600"
                  : "text-amber-500"
              }`}
            />
            PG Checkpointer: <strong className="font-mono">{health?.checkpointer || "..."}</strong>
          </span>
          <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            <Server className="h-3 w-3 text-sky-700" />
            MCP: <strong className="font-mono">{connectedMcpCount}/{servers.length || 3}</strong> ({tools.length} tools)
          </span>
          <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            Redis: <strong className="font-mono">{health?.redis || "..."}</strong>
          </span>
          <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-slate-700">
            Model: <strong className="font-mono">{health?.model || "deepseek-chat"}</strong>
          </span>
        </div>

        <div className="flex items-center gap-2">
          <span className="rounded-md bg-slate-100 px-2 py-1 text-xs text-slate-700">
            {user.username}
          </span>
          <button
            type="button"
            onClick={() => setShowInspector((v) => !v)}
            title="切换观测与代码仓面板"
            className="rounded-md border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-100"
          >
            {showInspector ? (
              <PanelRightClose className="h-4 w-4" />
            ) : (
              <PanelRightOpen className="h-4 w-4" />
            )}
          </button>
          <button
            type="button"
            onClick={handleLogout}
            title="退出登录"
            className="rounded-md border border-slate-200 p-1.5 text-slate-600 hover:bg-red-50 hover:text-red-700"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* Main 3-Pane Body */}
      <div className="flex flex-1 overflow-hidden">
        {/* Left Sidebar */}
        <aside className="flex w-72 shrink-0 flex-col border-r border-slate-200 bg-white">
          <div className="p-3 border-b border-slate-200">
            <button
              type="button"
              onClick={handleNewThread}
              className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-sky-900 px-3 py-2 text-xs font-medium text-white transition hover:bg-sky-800"
            >
              <Plus className="h-3.5 w-3.5" />
              新建研发会话
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1">
            <div className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              持久化会话 (PostgreSQL)
            </div>
            {threads.length === 0 ? (
              <div className="px-2 py-4 text-center text-xs text-slate-400">
                点击上方按钮开始新会话
              </div>
            ) : (
              threads.map((t) => (
                <div
                  key={t.id}
                  onClick={() => selectThread(t.id)}
                  className={`group flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-xs transition ${
                    activeThreadId === t.id
                      ? "bg-sky-50 font-medium text-sky-950"
                      : "text-slate-700 hover:bg-slate-100"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${
                        t.status === "awaiting_approval"
                          ? "bg-amber-500"
                          : t.status === "running"
                          ? "bg-sky-500 animate-pulse"
                          : t.status === "completed"
                          ? "bg-emerald-500"
                          : "bg-slate-300"
                      }`}
                    />
                    <span className="truncate">{t.title}</span>
                  </div>
                  <button
                    type="button"
                    onClick={(e) => handleDeleteThread(t.id, e)}
                    className="hidden rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600 group-hover:block"
                  >
                    <Trash2 className="h-3 w-3" />
                  </button>
                </div>
              ))
            )}
          </div>

          {/* MCP Tools Roster */}
          <div className="max-h-60 overflow-y-auto border-t border-slate-200 bg-slate-50/70 p-3 text-xs">
            <div className="mb-2 flex items-center justify-between">
              <span className="font-semibold text-slate-700">
                MCP 工具服务 (stdio)
              </span>
              <span className="font-mono text-[10px] text-emerald-700">
                LIVE
              </span>
            </div>
            <div className="space-y-2">
              {servers.map((srv) => (
                <div
                  key={srv.server}
                  className="rounded-lg border border-slate-200 bg-white p-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-semibold text-slate-800">
                      {srv.server}
                    </span>
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        srv.status === "connected"
                          ? "bg-emerald-500"
                          : "bg-red-500"
                      }`}
                    />
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {srv.tools.map((tName) => {
                      const info = tools.find((x) => x.name === tName);
                      return (
                        <span
                          key={tName}
                          title={info?.description}
                          className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[10px] ${
                            info?.requires_approval
                              ? "bg-amber-50 text-amber-800 border border-amber-200"
                              : "bg-slate-100 text-slate-600"
                          }`}
                        >
                          {info?.requires_approval && (
                            <Lock className="h-2.5 w-2.5" />
                          )}
                          {tName}
                        </span>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </aside>

        {/* Center Chat & Trajectory Pane */}
        <main className="flex flex-1 flex-col overflow-hidden">
          <div className="flex-1 overflow-y-auto px-6 py-5">
            <div className="mx-auto max-w-3xl space-y-5">
              {messages.length === 0 && !isStreaming && (
                <div className="py-8">
                  <h2 className="text-xl font-semibold tracking-tight text-slate-900">
                    FinPay 沙箱代码库 · 多智能体研发排障工作台
                  </h2>
                  <p className="mt-1.5 text-sm text-slate-600">
                    内置 Planner–Executor–Critic 状态机与 3 个真实 MCP stdio 工具服务（代码 AST 检索、规范文档与 SSRF 安全抓取、受控沙箱执行）。点击下方场景快速体验：
                  </p>
                  <div className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2">
                    {QUICK_PROMPTS.map((q) => (
                      <button
                        key={q.title}
                        type="button"
                        onClick={() => sendPrompt(q.prompt)}
                        className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:border-sky-400 hover:bg-sky-50/30"
                      >
                        <div className="text-sm font-semibold text-slate-900">
                          {q.title}
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-slate-600">
                          {q.desc}
                        </p>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {messages.map((m) => (
                <div key={m.id} className="space-y-2">
                  {m.role === "user" ? (
                    <div className="flex items-start justify-end gap-2.5">
                      <div className="max-w-[85%] rounded-2xl rounded-tr-sm bg-sky-900 px-4 py-2.5 text-sm leading-relaxed text-white shadow-sm">
                        {m.content}
                      </div>
                      <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-200 text-slate-700">
                        <User className="h-4 w-4" />
                      </div>
                    </div>
                  ) : (
                    <div className="flex items-start gap-2.5">
                      <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-sky-100 text-sky-900">
                        <Bot className="h-4 w-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        {m.metadata?.trajectory && (
                          <TrajectoryPanel
                            events={m.metadata.trajectory}
                            defaultOpen={false}
                          />
                        )}
                        <div className="rounded-2xl rounded-tl-sm border border-slate-200 bg-white px-4 py-3.5 text-sm text-slate-800 shadow-sm">
                          <div className="markdown-body">
                            <ReactMarkdown remarkPlugins={[remarkGfm]}>
                              {m.content}
                            </ReactMarkdown>
                          </div>
                          {m.metadata?.summary && (
                            <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-slate-100 pt-2 font-mono text-[11px] text-slate-400">
                              <span>
                                耗时 {(m.metadata.summary.latency_ms / 1000).toFixed(2)}s
                              </span>
                              {m.metadata.summary.ttft_ms && (
                                <span>
                                  TTFT {(m.metadata.summary.ttft_ms / 1000).toFixed(2)}s
                                </span>
                              )}
                              <span>
                                {m.metadata.summary.total_tokens} tokens
                              </span>
                              {m.metadata.summary.compression_saved_tokens > 0 && (
                                <span className="text-emerald-600">
                                  压缩省 {m.metadata.summary.compression_saved_tokens} tok
                                </span>
                              )}
                              <span>
                                ${Number(m.metadata.summary.estimated_cost_usd).toFixed(5)}
                              </span>
                            </div>
                          )}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              ))}

              {/* Live Trajectory + Streaming Answer */}
              {(isStreaming || liveTrajectory.length > 0 || liveAnswer) && (
                <div className="flex items-start gap-2.5">
                  <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-sky-100 text-sky-900">
                    <Bot className="h-4 w-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <TrajectoryPanel
                      events={liveTrajectory}
                      defaultOpen={true}
                      isLive={isStreaming}
                    />
                    {liveAnswer && (
                      <div className="rounded-2xl rounded-tl-sm border border-sky-200 bg-white px-4 py-3.5 text-sm text-slate-800 shadow-sm">
                        <div className="markdown-body">
                          <ReactMarkdown remarkPlugins={[remarkGfm]}>
                            {liveAnswer}
                          </ReactMarkdown>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* HITL Approval Interrupt Card */}
              {pendingApproval && (
                <ApprovalCard
                  approval={pendingApproval}
                  submitting={isStreaming}
                  onDecision={handleApprovalDecision}
                />
              )}

              {streamError && (
                <div className="flex items-center justify-between rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-700">
                  <div className="flex items-center gap-2">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>{streamError}</span>
                  </div>
                  {activeRunId && (
                    <button
                      type="button"
                      onClick={handleReplayEvents}
                      className="inline-flex items-center gap-1 rounded-md border border-red-300 bg-white px-2.5 py-1 font-medium text-red-700 hover:bg-red-50"
                    >
                      <RefreshCcw className="h-3 w-3" />
                      断线回放
                    </button>
                  )}
                </div>
              )}

              <div ref={bottomRef} />
            </div>
          </div>

          {/* Input Composer */}
          <div className="border-t border-slate-200 bg-white px-6 py-3">
            <div className="mx-auto max-w-3xl">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                <div className="flex items-center gap-4">
                  <label className="inline-flex cursor-pointer items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={enableHitl}
                      onChange={(e) => setEnableHitl(e.target.checked)}
                      className="rounded border-slate-300 text-sky-700"
                    />
                    <span>高危写/命令操作 HITL 审批拦截</span>
                  </label>
                  <label className="inline-flex cursor-pointer items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={enableCompression}
                      onChange={(e) => setEnableCompression(e.target.checked)}
                      className="rounded border-slate-300 text-sky-700"
                    />
                    <span>长链路上下文摘要压缩</span>
                  </label>
                </div>
                <div className="flex items-center gap-3 font-mono">
                  {rateLimitInfo && <span>{rateLimitInfo}</span>}
                  {lastSummary && (
                    <span>
                      最近: {lastSummary.total_tokens} tok · $
                      {Number(lastSummary.estimated_cost_usd).toFixed(5)}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex items-end gap-2">
                <textarea
                  rows={2}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      sendPrompt();
                    }
                  }}
                  placeholder="输入研发任务（如排查 Bug、查错误码 SOP、修改沙箱代码并跑 pytest）... Enter 发送，Shift+Enter 换行"
                  className="flex-1 resize-none rounded-xl border border-slate-300 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-900 outline-none focus:border-sky-600 focus:bg-white focus:ring-2 focus:ring-sky-100"
                />
                {isStreaming ? (
                  <button
                    type="button"
                    onClick={handleCancelStream}
                    className="inline-flex h-11 items-center gap-1.5 rounded-xl bg-red-600 px-4 text-xs font-medium text-white hover:bg-red-700"
                  >
                    <Square className="h-3.5 w-3.5 fill-current" />
                    中断生成
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => sendPrompt()}
                    disabled={!input.trim()}
                    className="inline-flex h-11 items-center gap-1.5 rounded-xl bg-sky-900 px-4 text-xs font-medium text-white hover:bg-sky-800 disabled:opacity-40"
                  >
                    <Send className="h-3.5 w-3.5" />
                    发送
                  </button>
                )}
              </div>
            </div>
          </div>
        </main>

        {/* Right Inspector Panel */}
        {showInspector && (
          <InspectorPanel
            refreshSignal={obsRefreshTick}
            selectedTraceId={selectedTraceId}
          />
        )}
      </div>
    </div>
  );
}

export default function Page() {
  return (
    <ErrorBoundary>
      <DevPilotWorkbench />
    </ErrorBoundary>
  );
}
