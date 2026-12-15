"""Unit tests for FinPay risk engine."""

from app.risk_engine import CircuitBreaker, RiskEngine, RiskEvent


def test_blacklist_and_blocked_country():
    engine = RiskEngine()
    res1 = engine.evaluate(RiskEvent("u1", "o1", 5000, "CN", 100.0, is_blacklisted=True))
    assert res1.decision == "BLOCK"
    assert res1.error_code == "ERR_RISK_4001"

    res2 = engine.evaluate(RiskEvent("u2", "o2", 5000, "KP", 101.0))
    assert res2.decision == "BLOCK"
    assert res2.error_code == "ERR_RISK_4002"


def test_amount_thresholds():
    engine = RiskEngine()
    review = engine.evaluate(RiskEvent("u3", "o3", 250_000, "CN", 100.0))
    assert review.decision == "MANUAL_REVIEW"
    assert review.error_code == "ERR_RISK_4005"

    hard_block = engine.evaluate(RiskEvent("u4", "o4", 1_200_000, "CN", 100.0))
    assert hard_block.decision == "BLOCK"
    assert hard_block.error_code == "ERR_RISK_4003"


def test_circuit_breaker_lifecycle():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=10.0)
    cb.record_failure(1.0)
    cb.record_failure(2.0)
    assert not cb.is_open(2.5)
    cb.record_failure(3.0)
    assert cb.is_open(5.0)
    assert not cb.is_open(13.5)
    cb.record_success()
    assert cb.consecutive_failures == 0
