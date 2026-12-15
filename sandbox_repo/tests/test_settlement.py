"""Unit tests for settlement state machine and cache helpers."""

import pytest

from app.cache_client import NULL_SENTINEL, choose_ttl_seconds, merchant_profile_key, should_renew_lock
from app.settlement import SettlementBatch, SettlementError, build_idempotency_key, compute_backoff_ms


def test_idempotency_key_order_independent():
    k1 = build_idempotency_key("m1", "2026-12-15", ["o2", "o1", "o2"])
    k2 = build_idempotency_key("m1", "2026-12-15", ["o1", "o2"])
    assert k1 == k2
    assert k1.startswith("settle:")


def test_settlement_state_transitions_and_retries():
    batch = SettlementBatch("b1", "m1", "2026-12-15", ["o1", "o2"], 10_000)
    batch.transition("LOCKED")
    batch.transition("FAILED")
    batch.transition("LOCKED")
    batch.transition("SETTLED")
    assert batch.state == "SETTLED"
    assert batch.attempts == 2

    with pytest.raises(SettlementError) as exc:
        batch.transition("LOCKED")
    assert exc.value.code == "ERR_SETTLE_5004"


def test_backoff_and_cache_helpers():
    assert [compute_backoff_ms(i) for i in (1, 2, 3)] == [200, 400, 800]
    assert merchant_profile_key("m99") == "finpay:v2:merchant:m99:profile"
    assert choose_ttl_seconds(None) == 45
    assert choose_ttl_seconds(NULL_SENTINEL) == 45
    assert choose_ttl_seconds({"ok": True}) == 300
    assert not should_renew_lock(5.0)
    assert should_renew_lock(10.0)
