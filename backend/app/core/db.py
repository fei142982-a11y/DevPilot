"""PostgreSQL 17 async connection pool and demo user bootstrap."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import get_settings
from app.core.security import hash_password


class DatabasePool:
    def __init__(self) -> None:
        self._pool: AsyncConnectionPool | None = None

    async def open(self) -> None:
        if self._pool is not None:
            return
        settings = get_settings()
        self._pool = AsyncConnectionPool(
            conninfo=settings.pg_dsn,
            min_size=2,
            max_size=12,
            open=False,
            kwargs={"autocommit": True, "row_factory": dict_row},
        )
        await self._pool.open(wait=True)
        await self._ensure_demo_user()

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def connection(self) -> AsyncIterator:
        if self._pool is None:
            await self.open()
        assert self._pool is not None
        async with self._pool.connection() as conn:
            yield conn

    async def _ensure_demo_user(self) -> None:
        settings = get_settings()
        async with self.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id FROM users WHERE username = %s",
                    (settings.demo_username,),
                )
                if await cur.fetchone() is None:
                    await cur.execute(
                        """
                        INSERT INTO users (id, username, password_hash, role)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (username) DO NOTHING
                        """,
                        (
                            f"usr_{uuid.uuid4().hex[:12]}",
                            settings.demo_username,
                            hash_password(settings.demo_password),
                            "admin",
                        ),
                    )


db_pool = DatabasePool()
