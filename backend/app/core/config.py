"""Centralized runtime settings loaded from backend/.env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_timeout_sec: int = 60
    llm_temperature: float = 0.1

    # PostgreSQL
    pg_dsn: str = "postgresql://postgres:postgres@127.0.0.1:5432/devpilot"

    # Redis & Rate limiting
    redis_url: str = "redis://127.0.0.1:6379/1"
    redis_enabled: bool = True
    rate_limit_capacity: int = 20
    rate_limit_refill_per_sec: float = 2.0

    # JWT Auth
    jwt_secret: str = "devpilot-local-change-me-in-prod-please"
    jwt_expire_hours: int = 24
    demo_username: str = "demo"
    demo_password: str = "devpilot-demo"

    # Agent governance & context engineering
    agent_max_steps: int = 8
    agent_max_critic_retries: int = 2
    context_max_tokens: int = 6000
    context_window_messages: int = 6
    tool_output_max_chars: int = 3500
    enable_context_compression: bool = True
    enable_hitl_approval: bool = True

    # Sandbox repo
    sandbox_repo_path: str = "../sandbox_repo"

    # Langfuse observability
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # Server
    app_host: str = "127.0.0.1"
    app_port: int = 8002
    cors_origins: str = "http://localhost:3002,http://127.0.0.1:3002"

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_sandbox_path(self) -> Path:
        raw = Path(self.sandbox_repo_path)
        if raw.is_absolute():
            return raw.resolve()
        return (BACKEND_DIR / raw).resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
