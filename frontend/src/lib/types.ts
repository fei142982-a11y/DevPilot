export interface UserInfo {
  id: string;
  username: string;
  role: string;
}

export interface HealthResponse {
  status: string;
  service: string;
  model: string;
  postgres: string;
  checkpointer: string;
  redis: string;
  langfuse: string;
  mcp_servers: MCPServerStatus[];
  mcp_tool_count: number;
}

export interface MCPServerStatus {
  server: string;
  module: string;
  transport: string;
  status: string;
  tool_count: number;
  tools: string[];
  error?: string;
}

export interface MCPToolInfo {
  name: string;
  server_name: string;
  description: string;
  requires_approval: boolean;
  risk_level: string;
  risk_reason: string;
}

export interface ThreadSummary {
  id: string;
  title: string;
  status: string;
  pending_approval_id?: string | null;
  last_trace_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TrajectoryEvent {
  id?: number;
  type: string;
  node?: string;
  label?: string;
  step?: number;
  thought?: string;
  decision?: string;
  tool_name?: string;
  server_name?: string;
  arguments?: Record<string, unknown>;
  ok?: boolean;
  latency_ms?: number;
  truncated?: boolean;
  output_preview?: string;
  plan?: {
    goal: string;
    needs_tools: boolean;
    complexity: string;
    steps: { id: number; title: string; tool_hint?: string }[];
  };
  verdict?: string;
  feedback?: string;
  retries?: number;
  saved_tokens?: number;
  total_saved_tokens?: number;
  kept_recent?: number;
  kind?: string;
  message?: string;
  approved?: boolean;
  comment?: string;
  error?: string;
}

export interface TraceSummary {
  trace_id: string;
  status: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  latency_ms: number;
  ttft_ms?: number | null;
  step_count: number;
  compression_saved_tokens: number;
  langfuse_synced: boolean;
}

export interface ThreadMessage {
  id: number | string;
  run_id?: string | null;
  role: "user" | "assistant" | "system";
  content: string;
  metadata?: {
    trace_id?: string;
    summary?: TraceSummary;
    trajectory?: TrajectoryEvent[];
  };
  created_at?: string;
}

export interface ApprovalRequest {
  id?: string;
  approval_id?: string;
  thread_id: string;
  run_id: string;
  tool_name: string;
  server_name: string;
  arguments: Record<string, unknown>;
  risk_level: string;
  risk_reason: string;
  status?: string;
}

export interface ObsSummary {
  total_traces: number;
  total_tokens: number;
  total_saved_tokens: number;
  total_cost_usd: number;
  avg_latency_ms: number;
  avg_ttft_ms: number;
  completed_count: number;
  awaiting_count: number;
}

export interface ObsTraceRow {
  id: string;
  thread_id: string;
  run_id: string;
  name: string;
  input_text: string;
  status: string;
  model: string;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  latency_ms: number;
  ttft_ms: number | null;
  step_count: number;
  compression_saved_tokens: number;
  langfuse_synced: boolean;
  started_at: string;
}

export interface ObsSpanRow {
  id: string;
  name: string;
  span_type: string;
  status: string;
  input_payload: Record<string, unknown>;
  output_payload: Record<string, unknown>;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  error_message?: string | null;
  started_at: string;
}

export interface SandboxFileItem {
  path: string;
  size_bytes: number;
}
