"""Ordium plan and credit-pack catalog (prices in DZD, charged through Chargily Pay).

The catalog lives in code, not in the database: a price change is a reviewed
commit, and a payment row stores the amount it was charged at, so changing a
price never rewrites history.
"""
from __future__ import annotations

from dataclasses import dataclass

FREE_PLAN_CODE = "free"

# Monthly cycles; an annual plan is paid once, at the plan's annual discount, and lasts 12.
INTERVAL_MONTHS = {"month": 1, "year": 12}
# Free plan: live orders per month.
FREE_PLAN_ORDER_LIMIT = 20

# Prepaid credits expire this many days after purchase.
CREDIT_VALIDITY_DAYS = 365
# Alert when the credits left drop to this share of the credits bought in the live lots.
CREDIT_WARNING_RATIO = 0.10
# Remind the merchant this many days before a paid plan ends (Chargily has no auto-renewal).
RENEWAL_REMINDER_DAYS = 3


@dataclass(frozen=True)
class Limits:
    max_stores: int | None  # active stores; None = unlimited
    max_connections: int | None  # active store connections (Shopify, WooCommerce, ...)
    shipping: bool  # carriers, automatic and manual dispatch


FREE_LIMITS = Limits(max_stores=1, max_connections=1, shipping=False)


@dataclass(frozen=True)
class Plan:
    code: str
    name: str
    monthly_price_dzd: int
    monthly_order_limit: int
    rank: int  # upgrade order: a plan may replace an active plan only with a higher rank
    annual_discount_percent: int
    limits: Limits

    def price_for(self, interval: str) -> int:
        if interval == "year":
            full = self.monthly_price_dzd * 12
            # Rounded to the nearest 100 DZD.
            return int(round(full * (100 - self.annual_discount_percent) / 100 / 100) * 100)
        return self.monthly_price_dzd


@dataclass(frozen=True)
class CreditPack:
    code: str
    orders: int
    price_dzd: int


PAID_PLANS: dict[str, Plan] = {
    plan.code: plan
    for plan in (
        Plan("starter", "Starter", 2_900, 1_000, 1, 20, Limits(1, 1, True)),
        Plan("pro", "Pro", 6_900, 3_000, 2, 20, Limits(None, None, True)),
        # Smaller discount: at full use Business has the thinnest margin.
        Plan("business", "Business", 19_900, 10_000, 3, 15, Limits(None, None, True)),
    )
}

CREDIT_PACKS: dict[str, CreditPack] = {
    pack.code: pack
    for pack in (
        CreditPack("credits_250", 250, 1_000),
        CreditPack("credits_1000", 1_000, 3_500),
        CreditPack("credits_3000", 3_000, 9_000),
    )
}


def plan_name(code: str | None) -> str:
    plan = PAID_PLANS.get(code or "")
    return plan.name if plan else "Free"


def limits_for(code: str | None) -> Limits:
    plan = PAID_PLANS.get(code or "")
    return plan.limits if plan else FREE_LIMITS
