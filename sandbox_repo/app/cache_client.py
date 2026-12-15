"""Redis cache key builders, null-value cache guard, and lock lease helpers."""

from __future__ import annotations

from app.config import CONFIG

NULL_SENTINEL = "__FINPAY_NULL__"


def merchant_profile_key(merchant_id: str) -> str:
    return f"{CONFIG.cache_key_prefix}:merchant:{merchant_id}:profile"


def settlement_lock_key(idempotency_key: str) -> str:
    return f"{CONFIG.cache_key_prefix}:lock:{idempotency_key}"


def choose_ttl_seconds(value: object | None) -> int:
    """Use short TTL for missing entities to prevent cache penetration."""
    if value is None or value == NULL_SENTINEL:
        return CONFIG.cache_null_ttl_seconds
    return CONFIG.cache_default_ttl_seconds


def should_renew_lock(elapsed_seconds: float) -> bool:
    """Renew distributed lock before TTL expires (every 10s for 30s TTL)."""
    return elapsed_seconds >= CONFIG.lock_renew_interval_seconds
