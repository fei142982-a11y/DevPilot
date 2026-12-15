"use client";

import React, { useState } from "react";
import { ShieldAlert, Check, X } from "lucide-react";
import type { ApprovalRequest } from "@/lib/types";

interface Props {
  approval: ApprovalRequest;
  submitting: boolean;
  onDecision: (approved: boolean, comment: string) => void;
}

export function ApprovalCard({ approval, submitting, onDecision }: Props) {
  const [comment, setComment] = useState("");
  const isCritical = approval.risk_level === "critical";

  return (
    <div
      className={`my-4 rounded-xl border-2 p-4 shadow-sm ${
        isCritical
          ? "border-red-300 bg-red-50/70"
          : "border-amber-300 bg-amber-50/70"
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <ShieldAlert
            className={`mt-0.5 h-5 w-5 shrink-0 ${
              isCritical ? "text-red-600" : "text-amber-600"
            }`}
          />
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-semibold text-slate-900">
                人工审批拦截 (LangGraph HITL Interrupt)
              </h3>
              <span
                className={`rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold uppercase ${
                  isCritical
                    ? "bg-red-200 text-red-900"
                    : "bg-amber-200 text-amber-900"
                }`}
              >
                {approval.risk_level}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-700">{approval.risk_reason}</p>
          </div>
        </div>
      </div>

      <div className="mt-3 rounded-lg border border-slate-200 bg-white p-3 text-xs">
        <div className="flex items-center gap-2 font-mono text-slate-800">
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
            MCP:{approval.server_name}
          </span>
          <strong>{approval.tool_name}</strong>
        </div>
        <pre className="mt-2 max-h-56 overflow-auto rounded bg-slate-900 p-2.5 font-mono text-[11px] text-slate-100 whitespace-pre-wrap">
          {JSON.stringify(approval.arguments, null, 2)}
        </pre>
      </div>

      <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center">
        <input
          type="text"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="可选审批意见（例如：仅输出建议补丁不要直接落盘）"
          className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-900 outline-none focus:border-sky-600"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={submitting}
            onClick={() => onDecision(false, comment || "人工拒绝写入，请改为给出建议方案")}
            className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-50 disabled:opacity-50"
          >
            <X className="h-3.5 w-3.5" />
            拒绝执行
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => onDecision(true, comment || "已核对参数与风险，批准执行")}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50"
          >
            <Check className="h-3.5 w-3.5" />
            批准并恢复执行
          </button>
        </div>
      </div>
    </div>
  );
}
