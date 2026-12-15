"""Global configuration constants for FinPay Settlement & Risk Service."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceConfig:
    # Pricing & Coupon settings (monetary units in cents unless noted)
    default_tax_rate: float = 0.06
    vip_discount_rate: float = 0.15
    vip_max_discount_cents: int = 5000  # Max 50.00 CNY VIP discount per order
    min_payable_cents: int = 100  # Floor 1.00 CNY for non-free paid orders

    # Risk control thresholds
    risk_window_seconds: int = 60
    risk_max_orders_per_window: int = 5
    risk_manual_review_amount_cents: int = 200_000  # 2000.00 CNY triggers manual review
    risk_hard_block_amount_cents: int = 1_000_000   # 10000.00 CNY hard block
    blocked_countries: tuple[str, ...] = ("KP", "SY", "IR")

    # Settlement retry & locking
    settlement_lock_ttl_seconds: int = 30
    settlement_max_retries: int = 3
    settlement_base_backoff_ms: int = 200
    settlement_max_batch_size: int = 500

    # Cache & Redis guardrails
    cache_key_prefix: str = "finpay:v2"
    cache_default_ttl_seconds: int = 300
    cache_null_ttl_seconds: int = 45
    lock_renew_interval_seconds: int = 10


CONFIG = ServiceConfig()
