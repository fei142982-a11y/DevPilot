import type {
  ApprovalRequest,
  HealthResponse,
  MCPServerStatus,
  MCPToolInfo,
  ObsSpanRow,
  ObsSummary,
  ObsTraceRow,
  SandboxFileItem,
  ThreadMessage,
  ThreadSummary,
  UserInfo,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8002";

const TOKEN_KEY = "devpilot_jwt_token";

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token: string | null): void {
  if (typeof window === "undefined") return;
  if (token) {
    window.localStorage.setItem(TOKEN_KEY, token);
  } else {
    window.localStorage.removeItem(TOKEN_KEY);
  }
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  requireAuth = true
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (requireAuth) {
    const token = getStoredToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errBody = await resp.json();
      detail = errBody.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  health: () => apiFetch<HealthResponse>("/api/health", {}, false),

  login: (username: string, password: string) =>
    apiFetch<{ access_token: string; user: UserInfo }>(
      "/api/auth/login",
      { method: "POST", body: JSON.stringify({ username, password }) },
      false
    ),

  register: (username: string, password: string) =>
    apiFetch<{ access_token: string; user: UserInfo }>(
      "/api/auth/register",
      { method: "POST", body: JSON.stringify({ username, password }) },
      false
    ),

  me: () => apiFetch<{ user: UserInfo }>("/api/auth/me"),

  listTools: () =>
    apiFetch<{ servers: MCPServerStatus[]; tools: MCPToolInfo[] }>(
      "/api/mcp/tools"
    ),

  listThreads: () => apiFetch<{ threads: ThreadSummary[] }>("/api/threads"),

  createThread: (title = "新建研发会话") =>
    apiFetch<{ thread: ThreadSummary }>("/api/threads", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),

  getThread: (threadId: string) =>
    apiFetch<{
      thread: ThreadSummary;
      messages: ThreadMessage[];
      pending_approval: ApprovalRequest | null;
    }>(`/api/threads/${threadId}`),

  deleteThread: (threadId: string) =>
    apiFetch<{ deleted: string }>(`/api/threads/${threadId}`, {
      method: "DELETE",
    }),

  cancelRun: (runId: string) =>
    apiFetch<{ run_id: string; cancelled: boolean }>(
      `/api/runs/${runId}/cancel`,
      { method: "POST" }
    ),

  replayRunEvents: (runId: string, lastEventId: number) =>
    apiFetch<{
      run_id: string;
      count: number;
      events: { id: number; payload: { type: string; data: Record<string, unknown> } }[];
    }>(`/api/runs/${runId}/events?last_event_id=${lastEventId}`),

  obsSummary: () =>
    apiFetch<{ summary: ObsSummary }>("/api/observability/summary"),

  obsTraces: (limit = 20) =>
    apiFetch<{ traces: ObsTraceRow[] }>(
      `/api/observability/traces?limit=${limit}`
    ),

  obsTraceDetail: (traceId: string) =>
    apiFetch<{ trace: ObsTraceRow; spans: ObsSpanRow[] }>(
      `/api/observability/traces/${traceId}`
    ),

  sandboxFiles: () =>
    apiFetch<{ root: string; files: SandboxFileItem[] }>("/api/sandbox/files"),

  sandboxFile: (path: string) =>
    apiFetch<{ path: string; content: string }>(
      `/api/sandbox/file?path=${encodeURIComponent(path)}`
    ),
};

export interface SSEHandlers {
  onEvent: (eventId: number, eventType: string, data: Record<string, unknown>) => void;
  onRateLimitHeader?: (remaining: string | null, backend: string | null) => void;
}

export async function consumeSSEStream(
  urlPath: string,
  body: Record<string, unknown>,
  handlers: SSEHandlers,
  signal: AbortSignal
): Promise<void> {
  const token = getStoredToken();
  const resp = await fetch(`${API_BASE}${urlPath}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      detail = err.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }

  handlers.onRateLimitHeader?.(
    resp.headers.get("X-RateLimit-Remaining"),
    resp.headers.get("X-RateLimit-Backend")
  );

  if (!resp.body) {
    throw new Error("Empty SSE response stream");
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sepIndex = buffer.indexOf("\n\n");
    while (sepIndex !== -1) {
      const frame = buffer.slice(0, sepIndex).trim();
      buffer = buffer.slice(sepIndex + 2);
      if (frame) {
        let eventId = 0;
        let eventType = "message";
        const dataLines: string[] = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith("id:")) {
            const parsed = Number.parseInt(line.slice(3).trim(), 10);
            if (!Number.isNaN(parsed)) eventId = parsed;
          } else if (line.startsWith("event:")) {
            eventType = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trim());
          }
        }
        if (dataLines.length > 0) {
          try {
            const parsed = JSON.parse(dataLines.join("\n"));
            const innerData = (parsed.data ?? parsed) as Record<string, unknown>;
            handlers.onEvent(eventId, parsed.type || eventType, innerData);
          } catch {
            // ignore malformed chunk
          }
        }
      }
      sepIndex = buffer.indexOf("\n\n");
    }
  }
}
