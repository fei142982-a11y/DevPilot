# DevPilot 项目协作规则

本项目是麻飞的校招旗舰工程作品：`DevPilot`（基于 LangGraph + MCP 的多智能体研发助手与流式 Web 工作台）。

## 关键约定
- Python 虚拟环境固定在 `backend/.venv`（基于 Python 3.12，禁止使用系统 PATH 中的 Python 3.7）。
- 前端基于 Next.js App Router + TypeScript + Tailwind CSS（端口 `3002`），后端基于 FastAPI + LangGraph + MCP（端口 `8002`）。
- 本地免 Docker PostgreSQL 17 位于 `E:\Projects\_tools\pgsql`（独立数据库 `devpilot`），便携 Redis 8 位于 `E:\Projects\_tools\redis`（独立使用 Redis DB `1`，与 DocMind DB `0` 隔离），统一通过 `scripts/infra-local.ps1` 启停。
- 三个 MCP Server（`code_search` / `sandbox_exec` / `docs_web`）均使用官方 `mcp` SDK 通过 stdio 真实通信，严禁越界读写 `sandbox_repo` 之外的宿主文件。
- 严禁把 `backend/.env` 中的真实 API Key 或 JWT 密钥提交至 Git。
- 修改后端核心逻辑后必须运行 `backend\.venv\Scripts\python.exe -m pytest backend\tests -v` 验证全部单测通过。
