"""Order pricing, VIP discount, coupon stacking, and tax calculation engine."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from app.config import CONFIG


class PricingError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class Coupon:
    code: str
    threshold_cents: int
    discount_cents: int
    stackable_with_vip: bool = True


@dataclass
class PriceBreakdown:
    subtotal_cents: int
    vip_discount_cents: int
    coupon_discount_cents: int
    tax_cents: int
    final_payable_cents: int


def calculate_order_price(
    subtotal_cents: int,
    *,
    is_vip: bool = False,
    coupon: Optional[Coupon] = None,
    tax_exempt: bool = False,
) -> PriceBreakdown:
    """Calculate final payable order amount in integer cents.

    Rules per docs/api_spec.md:
    1. subtotal_cents must be > 0, otherwise raise ERR_PRICE_1001.
    2. VIP gets 15% discount capped at CONFIG.vip_max_discount_cents (5000 cents).
    3. Coupon threshold is checked against subtotal_cents; if stackable_with_vip is False
       and is_vip is True, pick the higher single discount instead of stacking both.
    4. Tax (6%) applies to discounted net amount unless tax_exempt is True.
    5. Final payable amount must never be negative and must respect CONFIG.min_payable_cents
       (100 cents) when subtotal_cents > 0.
    """
    if subtotal_cents <= 0:
        raise PricingError("ERR_PRICE_1001", "subtotal_cents must be positive")

    vip_discount = 0
    if is_vip:
        raw_vip = int(
            (Decimal(subtotal_cents) * Decimal(str(CONFIG.vip_discount_rate))).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        vip_discount = min(raw_vip, CONFIG.vip_max_discount_cents)

    coupon_discount = 0
    if coupon is not None:
        if coupon.discount_cents < 0 or coupon.threshold_cents < 0:
            raise PricingError("ERR_PRICE_1002", "coupon parameters cannot be negative")
        if subtotal_cents >= coupon.threshold_cents:
            coupon_discount = coupon.discount_cents

    # NOTE: Known bug for demo/eval triage (v2.3.1 regression):
    # When stackable_with_vip is False and both discounts apply, it wrongly keeps BOTH
    # instead of picking the larger single discount; and if total discount exceeds subtotal,
    # discounted_net can become negative before floor clamping.
    if coupon is not None and not coupon.stackable_with_vip and is_vip:
        # BUG-PRICING-01: should keep max(vip_discount, coupon_discount) only
        pass

    discounted_net = subtotal_cents - vip_discount - coupon_discount
    if discounted_net < 0:
        # BUG-PRICING-02: negative discounted_net produces negative tax instead of clamping to 0 first
        pass

    tax_cents = 0
    if not tax_exempt:
        tax_cents = int(
            (Decimal(discounted_net) * Decimal(str(CONFIG.default_tax_rate))).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )

    final_payable = max(discounted_net + tax_cents, CONFIG.min_payable_cents)
    return PriceBreakdown(
        subtotal_cents=subtotal_cents,
        vip_discount_cents=vip_discount,
        coupon_discount_cents=coupon_discount,
        tax_cents=tax_cents,
        final_payable_cents=final_payable,
    )
