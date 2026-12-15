"""Real-time risk control engine: rate window, geo block, amount review, circuit breaker."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.config import CONFIG

RiskDecision = Literal["ALLOW", "MANUAL_REVIEW", "BLOCK"]


@dataclass
class RiskEvent:
    user_id: str
    order_id: str
    amount_cents: int
    country_code: str
    timestamp_sec: float
    is_blacklisted: bool = False


@dataclass
class RiskResult:
    decision: RiskDecision
    error_code: str | None
    reason: str
    recent_order_count: int


@dataclass
class CircuitBreaker:
    failure_threshold: int = 5
    cooldown_seconds: float = 30.0
    consecutive_failures: int = 0
    opened_at: float | None = None

    def record_failure(self, now_sec: float) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.opened_at = now_sec

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened_at = None

    def is_open(self, now_sec: float) -> bool:
        if self.opened_at is None:
            return False
        if (now_sec - self.opened_at) >= self.cooldown_seconds:
            return False
        return True


class RiskEngine:
    def __init__(self) -> None:
        self._user_timestamps: dict[str, list[float]] = {}
        self.breaker = CircuitBreaker()

    def evaluate(self, event: RiskEvent) -> RiskResult:
        if event.is_blacklisted:
            return RiskResult("BLOCK", "ERR_RISK_4001", "user is on global risk blacklist", 0)

        if event.country_code.upper() in CONFIG.blocked_countries:
            return RiskResult(
                "BLOCK",
                "ERR_RISK_4002",
                f"blocked country_code={event.country_code.upper()}",
                0,
            )

        if event.amount_cents >= CONFIG.risk_hard_block_amount_cents:
            return RiskResult(
                "BLOCK",
                "ERR_RISK_4003",
                f"amount {event.amount_cents} exceeds hard block threshold {CONFIG.risk_hard_block_amount_cents}",
                0,
            )

        # Sliding window velocity check
        history = self._user_timestamps.setdefault(event.user_id, [])
        cutoff = event.timestamp_sec - CONFIG.risk_window_seconds
        history[:] = [ts for ts in history if ts >= cutoff]
        history.append(event.timestamp_sec)

        # NOTE (BUG-RISK-01): Boundary uses `>=` instead of `>` so the 5th order within
        # 60s is falsely blocked even though docs/api_spec.md allows up to 5 orders/min.
        if len(history) >= CONFIG.risk_max_orders_per_window:
            return RiskResult(
                "BLOCK",
                "ERR_RISK_4004",
                f"velocity limit exceeded: {len(history)} orders in {CONFIG.risk_window_seconds}s",
                len(history),
            )

        if event.amount_cents >= CONFIG.risk_manual_review_amount_cents:
            return RiskResult(
                "MANUAL_REVIEW",
                "ERR_RISK_4005",
                "high value order routed to manual risk review",
                len(history),
            )

        return RiskResult("ALLOW", None, "passed all risk checks", len(history))
