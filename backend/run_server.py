"""Windows-safe uvicorn launcher ensuring SelectorEventLoop for psycopg3 async."""

from __future__ import annotations

import asyncio
import selectors
import sys

import uvicorn

from app.core.config import get_settings


def main() -> None:
    settings = get_settings()
    config = uvicorn.Config(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
    )
    server = uvicorn.Server(config)

    if sys.platform == "win32":
        asyncio.run(
            server.serve(),
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
