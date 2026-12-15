"""Redis 8 token-bucket rate limiter & SSE replay event buffer with in-memory fallback."""

from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import redis.asyncio as aioredis

from app.core.config import get_settings

# Atomic Lua token bucket script in Redis
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil then
    tokens = capacity
    last_ts = now
else
    local delta = math.max(0, now - last_ts)
    tokens = math.min(capacity, tokens + delta * refill_rate)
end

local allowed = 0
if tokens >= requested then
    tokens = tokens - requested
    allowed = 1
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, 120)
return {allowed, tostring(tokens)}
"""


@dataclass
class RateLimitResult:
    allowed: bool
    remaining: float
    backend: str


class RedisRuntime:
    def __init__(self) -> None:
        self._client: aioredis.Redis | None = None
        self._available: bool = False
        self._local_buckets: dict[str, tuple[float, float]] = {}
        self._local_events: dict[str, deque[tuple[int, dict[str, Any]]]] = {}

    async def connect(self) -> bool:
        settings = get_settings()
        if not settings.redis_enabled:
            self._available = False
            return False
        try:
            self._client = aioredis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            await self._client.ping()
            self._available = True
            return True
        except Exception:
            self._available = False
            self._client = None
            return False

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        self._available = False

    @property
    def is_redis_connected(self) -> bool:
        return self._available and self._client is not None

    async def check_rate_limit(self, key: str, cost: float = 1.0) -> RateLimitResult:
        settings = get_settings()
        capacity = float(settings.rate_limit_capacity)
        refill = float(settings.rate_limit_refill_per_sec)
        now = time.time()

        if self.is_redis_connected and self._client is not None:
            try:
                res = await self._client.eval(
                    _TOKEN_BUCKET_LUA,
                    1,
                    f"devpilot:rl:{key}",
                    capacity,
                    refill,
                    now,
                    cost,
                )
                return RateLimitResult(
                    allowed=int(res[0]) == 1,
                    remaining=round(float(res[1]), 2),
                    backend="redis",
                )
            except Exception:
                self._available = False

        # Fallback: process-local token bucket
        tokens, last_ts = self._local_buckets.get(key, (capacity, now))
        tokens = min(capacity, tokens + max(0.0, now - last_ts) * refill)
        allowed = tokens >= cost
        if allowed:
            tokens -= cost
        self._local_buckets[key] = (tokens, now)
        return RateLimitResult(allowed=allowed, remaining=round(tokens, 2), backend="memory")

    async def push_sse_event(self, run_id: str, event_id: int, payload: dict[str, Any]) -> None:
        """Persist SSE events briefly so clients can reconnect via Last-Event-ID."""
        record = {"id": event_id, "payload": payload}
        if self.is_redis_connected and self._client is not None:
            try:
                key = f"devpilot:sse:{run_id}"
                await self._client.rpush(key, json.dumps(record, ensure_ascii=False))
                await self._client.ltrim(key, -300, -1)
                await self._client.expire(key, 1800)
                return
            except Exception:
                self._available = False

        buf = self._local_events.setdefault(run_id, deque(maxlen=300))
        buf.append((event_id, payload))

    async def read_sse_events_after(self, run_id: str, last_event_id: int) -> list[tuple[int, dict[str, Any]]]:
        if self.is_redis_connected and self._client is not None:
            try:
                key = f"devpilot:sse:{run_id}"
                raw_items = await self._client.lrange(key, 0, -1)
                result: list[tuple[int, dict[str, Any]]] = []
                for raw in raw_items:
                    item = json.loads(raw)
                    eid = int(item["id"])
                    if eid > last_event_id:
                        result.append((eid, item["payload"]))
                return result
            except Exception:
                self._available = False

        buf = self._local_events.get(run_id)
        if not buf:
            return []
        return [(eid, payload) for eid, payload in buf if eid > last_event_id]


redis_runtime = RedisRuntime()
