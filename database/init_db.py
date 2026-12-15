"""Initialize DevPilot PostgreSQL database and schema (idempotent)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg


def _connect_with_retry(dsn: str, retries: int = 8) -> psycopg.Connection:
    last_exc: Exception | None = None
    for i in range(retries):
        try:
            return psycopg.connect(dsn, autocommit=True)
        except psycopg.OperationalError as exc:
            last_exc = exc
            time.sleep(0.5 * (i + 1))
    assert last_exc is not None
    raise last_exc


def _load_dsn() -> str:
    env_file = Path(__file__).resolve().parents[1] / "backend" / ".env"
    if env_file.exists():
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "PG_DSN" and v.strip():
                return v.strip()
    return os.getenv("PG_DSN", "postgresql://postgres:postgres@127.0.0.1:5432/devpilot")


def ensure_database(dsn: str) -> None:
    parsed = urlparse(dsn)
    db_name = parsed.path.lstrip("/") or "devpilot"
    admin_dsn = urlunparse(parsed._replace(path="/postgres"))

    with _connect_with_retry(admin_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
            if cur.fetchone() is None:
                cur.execute(f'CREATE DATABASE "{db_name}"')
                print(f"[OK] Created PostgreSQL database: {db_name}")
            else:
                print(f"[OK] PostgreSQL database exists: {db_name}")


def apply_schema(dsn: str) -> None:
    schema_path = Path(__file__).resolve().parent / "schema.sql"
    sql = schema_path.read_text(encoding="utf-8")
    with _connect_with_retry(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
    print("[OK] Applied DevPilot PostgreSQL schema.")


def main() -> None:
    dsn = _load_dsn()
    ensure_database(dsn)
    apply_schema(dsn)


if __name__ == "__main__":
    main()
