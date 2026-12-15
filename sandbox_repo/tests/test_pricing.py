"""Unit tests for FinPay pricing engine."""

import pytest

from app.pricing import Coupon, PricingError, calculate_order_price


def test_basic_order_with_tax():
    res = calculate_order_price(10_000)
    assert res.vip_discount_cents == 0
    assert res.coupon_discount_cents == 0
    assert res.tax_cents == 600
    assert res.final_payable_cents == 10_600


def test_vip_discount_capped_at_5000():
    res = calculate_order_price(100_000, is_vip=True, tax_exempt=True)
    assert res.vip_discount_cents == 5_000
    assert res.final_payable_cents == 95_000


def test_invalid_subtotal_raises_error():
    with pytest.raises(PricingError) as exc:
        calculate_order_price(0)
    assert exc.value.code == "ERR_PRICE_1001"


def test_stackable_coupon_with_vip():
    coupon = Coupon(code="STACK20", threshold_cents=10_000, discount_cents=2_000, stackable_with_vip=True)
    res = calculate_order_price(20_000, is_vip=True, coupon=coupon, tax_exempt=True)
    assert res.vip_discount_cents == 3_000
    assert res.coupon_discount_cents == 2_000
    assert res.final_payable_cents == 15_000
