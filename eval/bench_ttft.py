"""Local TTFT, SSE streaming, and Redis token-bucket concurrency benchmark for DevPilot."""

from __future__ import annotations

import asyncio
import json
import statistics
import time

import httpx

BASE_URL = "http://127.0.0.1:8002"


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        # 1. Authenticate via JWT
        login = await client.post("/api/auth/login", json={"username": "demo", "password": "devpilot-demo"})
        login.raise_for_status()
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 2. Create a benchmark thread
        th = await client.post("/api/threads", json={"title": "TTFT Benchmark"}, headers=headers)
        th.raise_for_status()
        thread_id = th.json()["thread"]["id"]

        # 3. Measure fast-path SSE First-Event & TTFT across 5 runs
        first_event_latencies = []
        ttft_latencies = []
        prompts = [
            "你好，简单用一句话介绍 DevPilot 的核心架构。",
            "解释一下什么是 MCP 协议，两句话即可。",
            "LangGraph Checkpointer 的主要作用是什么？一句话回答。",
            "SSE 和 WebSocket 在 AI 流式对话里的区别是什么？一句话回答。",
            "令牌桶限流和固定窗口限流的核心差异是什么？一句话回答。",
        ]
        for q in prompts:
            t0 = time.perf_counter()
            first_ev_ms = None
            ttft_ms = None
            async with client.stream(
                "POST",
                f"/api/threads/{thread_id}/chat/stream",
                json={"query": q, "enable_hitl": True, "enable_compression": True},
                headers=headers,
            ) as resp:
                resp.raise_for_status()
                cur_event = ""
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        cur_event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        now_ms = (time.perf_counter() - t0) * 1000
                        if first_ev_ms is None:
                            first_ev_ms = now_ms
                        if cur_event == "answer_delta" and ttft_ms is None:
                            ttft_ms = now_ms
            if first_ev_ms is not None:
                first_event_latencies.append(round(first_ev_ms, 2))
            if ttft_ms is not None:
                ttft_latencies.append(round(ttft_ms, 2))

        # 4. Concurrent read API stress test (50 concurrent /api/health & /api/mcp/tools)
        t_start = time.perf_counter()
        tasks = [client.get("/api/mcp/tools", headers=headers) for _ in range(50)]
        resps = await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - t_start
        ok_count = sum(1 for r in resps if r.status_code == 200)

        # 5. Cleanup benchmark thread
        await client.delete(f"/api/threads/{thread_id}", headers=headers)

        report = {
            "sse_first_event_ms_samples": first_event_latencies,
            "sse_first_event_avg_ms": round(statistics.mean(first_event_latencies), 2) if first_event_latencies else None,
            "answer_ttft_ms_samples": ttft_latencies,
            "answer_ttft_avg_ms": round(statistics.mean(ttft_latencies), 2) if ttft_latencies else None,
            "answer_ttft_p50_ms": round(statistics.median(ttft_latencies), 2) if ttft_latencies else None,
            "concurrent_50_mcp_tools_ok": ok_count,
            "concurrent_50_qps": round(50 / max(0.001, elapsed), 2),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
