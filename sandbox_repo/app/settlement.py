"""Idempotent settlement batch state machine and exponential backoff retry."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Literal

from app.config import CONFIG

BatchState = Literal["PENDING", "LOCKED", "SETTLED", "FAILED"]

ALLOWED_TRANSITIONS: dict[BatchState, set[BatchState]] = {
    "PENDING": {"LOCKED"},
    "LOCKED": {"SETTLED", "FAILED"},
    "FAILED": {"LOCKED"},
    "SETTLED": set(),
}


class SettlementError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def build_idempotency_key(merchant_id: str, settle_date: str, order_ids: list[str]) -> str:
    """Build deterministic SHA-256 idempotency key independent of input order."""
    canonical = f"{merchant_id}|{settle_date}|{','.join(sorted(set(order_ids)))}"
    return f"settle:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:24]}"


def compute_backoff_ms(attempt: int) -> int:
    """Compute exponential backoff delay in milliseconds (attempt starts at 1)."""
    if attempt < 1:
        raise SettlementError("ERR_SETTLE_5001", "attempt must be >= 1")
    return CONFIG.settlement_base_backoff_ms * (2 ** (attempt - 1))


@dataclass
class SettlementBatch:
    batch_id: str
    merchant_id: str
    settle_date: str
    order_ids: list[str]
    total_amount_cents: int
    state: BatchState = "PENDING"
    attempts: int = 0
    idempotency_key: str = field(init=False)

    def __post_init__(self) -> None:
        if len(self.order_ids) == 0:
            raise SettlementError("ERR_SETTLE_5002", "settlement batch cannot be empty")
        if len(self.order_ids) > CONFIG.settlement_max_batch_size:
            raise SettlementError(
                "ERR_SETTLE_5003",
                f"batch size {len(self.order_ids)} exceeds max {CONFIG.settlement_max_batch_size}",
            )
        self.idempotency_key = build_idempotency_key(
            self.merchant_id, self.settle_date, self.order_ids
        )

    def transition(self, next_state: BatchState) -> None:
        allowed = ALLOWED_TRANSITIONS[self.state]
        if next_state not in allowed:
            raise SettlementError(
                "ERR_SETTLE_5004",
                f"illegal transition {self.state} -> {next_state}",
            )
        if next_state == "LOCKED":
            if self.attempts >= CONFIG.settlement_max_retries:
                raise SettlementError(
                    "ERR_SETTLE_5005",
                    f"max retries ({CONFIG.settlement_max_retries}) exhausted",
                )
            self.attempts += 1
        self.state = next_state
