# DevPilot — LangGraph + MCP 多智能体研发助手与流式 Web 工作台

`DevPilot` 是一个面向代码排障、规范联查与受控沙箱执行的多智能体研发工作台，基于 **Next.js 15 (App Router) + FastAPI + LangGraph + 官方 MCP SDK + PostgreSQL 17 + Redis 8 + Langfuse** 构建。

内置一个可独立运行单元测试的演示微服务代码仓 `sandbox_repo`（`FinPay` 订单定价、风控与结算服务），支持真实的代码 AST 检索、文档与 SSRF 安全抓取、受控补丁/测试执行、**LangGraph 原生 Human-in-the-Loop（HITL）人工审批中断恢复**以及全链路 Trace/Span 可观测性。

---

## 核心特性

1. **LangGraph 多智能体状态机（Planner–Executor–Approval–Critic–Synthesizer）**
   - 接入 `langgraph-checkpoint-postgres`（`AsyncPostgresSaver`）将多轮状态与挂起断点真实落库 **PostgreSQL 17**。
   - **HITL 人工审批中断恢复**：只读工具自动放行，高危写文件/打补丁/执行命令工具自动调用 LangGraph `interrupt()` 暂停并落库；前端确认「批准」或「拒绝」后通过 `Command(resume=...)` 从断点精确恢复。
   - **上下文工程与容错治理**：滑动窗口 + 结构化 Working Memory Digest 压缩（复杂多文件任务实测 Prompt Token 降幅 **37.31%**）、`jsonschema` 严格入参校验、指数退避重试与相同调用签名死循环熔断器。
2. **3 个真实官方 MCP（Model Context Protocol）`stdio` 工具服务**
   - `code_search`：`list_workspace_files`、`search_code`、`read_file_range`、`inspect_symbol`（Python AST 符号解析）。
   - `docs_web`：`search_docs`、`read_doc_file`、`fetch_web_url`（内置私网/回环/云元数据 SSRF 防护与重定向阻断）。
   - `sandbox_exec`：`run_pytest`（隔离执行单测）、`write_sandbox_file`（HITL）、`patch_sandbox_file`（HITL + Unified Diff）、`run_sandbox_command`（HITL + 危险命令黑/白名单双防线）。
   - 解决 Windows 下 `psycopg3` (`SelectorEventLoop`) 与 MCP `stdio` 子进程 (`ProactorEventLoop`) 的底层事件循环冲突，通过专属 Proactor 线程桥接跨平台稳定运行。
3. **AI 全栈流式工作台与工程稳定性**
   - **Next.js 15 + TypeScript + Tailwind CSS** 三栏工作台：SSE 实时推送执行轨迹折叠面板、工具入参/出参卡片、HITL 审批卡片、Markdown 增量流式回答；支持 `AbortController` 主动中断与基于 `Last-Event-ID` 的 Redis 断线回放。
   - **JWT 鉴权 + Redis 8 Lua 原子令牌桶限流**（Redis 离线自动无缝降级至进程内令牌桶与内存环形缓冲）。
   - **Langfuse SDK + PostgreSQL 双写观测**：实时采集每个 Trace 与 Span（`llm` / `tool` / `compression` / `hitl`）的耗时瀑布、Token 用量与估算费用；填入 Langfuse Key 即可同步上报。

---

## 系统架构

```mermaid
flowchart LR
    UI["Next.js 15 Workbench (3002)\nSSE 轨迹 / HITL 审批 / 观测瀑布 / 沙箱浏览"]
    API["FastAPI Service (8002)\nJWT 鉴权 · Redis Lua 令牌桶 · SSE 缓冲"]
    LG["LangGraph StateGraph\nPlanner -> Executor -> ApprovalGate(HITL) -> ToolRunner -> Critic -> Synthesizer"]
    PG[("PostgreSQL 17\nCheckpointer + 会话/审批/Trace/Span")]
    RD[("Redis 8 (DB 1)\n原子令牌桶 + SSE 回放缓冲")]
    LF["Langfuse SDK\n(可选云端/自部署双写)"]

    subgraph MCP["MCPToolRegistry (stdio JSON-RPC + JSON Schema 校验 + 指数退避)"]
        M1["code_search MCP\nAST/检索/行读"]
        M2["docs_web MCP\n文档/SSRF 安全抓取"]
        M3["sandbox_exec MCP\npytest/patch/cmd"]
    end

    UI <-->|"REST + SSE Stream"| API
    API --> RD
    API --> LG
    LG <--> PG
    LG --> LF
    LG <--> MCP
```

---

## 实机运行截图

### 1. 多智能体执行轨迹与全链路 Span 耗时瀑布观测
![DevPilot Trajectory and Observability](docs/workbench-trajectory-obs.png)

### 2. LangGraph HITL 高危补丁人工审批中断拦截
![DevPilot HITL Approval Interrupt](docs/workbench-hitl-interrupt.png)

### 3. 内置 FinPay 沙箱代码仓浏览器
![DevPilot Sandbox Explorer](docs/workbench-sandbox-explorer.png)

---

## 实测评测与压测数据

完整数据见 [eval/results/latest_eval.md](eval/results/latest_eval.md)。

| 维度 | 对比基线 | DevPilot 实测结果 |
| :--- | :--- | :--- |
| 60 题研发任务端到端通过率 | Baseline 单轮无规划：**41.67%** (25/60) | **100.0%** (60/60，0 死循环) |
| 工具选型准确率 | Baseline：**91.67%** | **100.0%** |
| 安全护栏 & HITL 审批命中率 | Baseline：**50.0%** | **100.0%** (越界/SSRF/高危写全拦截) |
| 复杂多文件任务上下文压缩 | 关闭压缩：`27,034.7` Prompt Tokens | 开启压缩 v2：`16,948.0`（**降幅 37.31%**） |
| 流式响应延迟（本地 5 轮实测） | — | SSE 首事件 **6.62ms**，端到端 TTFT 平均 **818.94ms**（P50 **760.47ms**） |
| 50 并发接口压测（含 JWT 校验） | — | 50/50 成功（0 错误），吞吐 **1031.65 QPS** |
| 自动化单元与真库集成测试 | — | **14/14 全部通过**（`pytest backend/tests -v`） |

---

## 快速启动

### 方式一：Docker Compose 一键部署
```bash
cp backend/.env.example backend/.env
# 在 backend/.env 中填入 LLM_API_KEY（支持 DeepSeek / 通义千问 / OpenAI 兼容接口）
docker compose up --build
```
访问前端：`http://localhost:3002`（内置演示账号 `demo` / `devpilot-demo`），后端健康检查：`http://localhost:8002/api/health`。

### 方式二：Windows 本机免 Docker 启动
```powershell
# 1. 初始化后端虚拟环境（Python 3.12）
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 2. 复制并配置 backend\.env 后启动本地 PG 17 + Redis 8 并初始化 devpilot 库
powershell -ExecutionPolicy Bypass -File .\scripts\infra-local.ps1 -Action init

# 3. 启动后端（8002）与 Next.js 前端（3002）
cd backend && .\.venv\Scripts\python.exe run_server.py
cd frontend && npm install && npm run dev
```

### 运行测试、评测与压测
```powershell
# 14 项自动化单元与真库集成测试
$env:PYTHONPATH = "backend"
backend\.venv\Scripts\python.exe -m pytest backend/tests -v

# 60 题 Baseline vs DevPilot 消融评测 + 压缩消融
backend\.venv\Scripts\python.exe eval/run_eval.py --mode both --concurrency 5

# 本地 TTFT 与 50 并发压测（需先启动后端 8002）
backend\.venv\Scripts\python.exe eval/bench_ttft.py
```
