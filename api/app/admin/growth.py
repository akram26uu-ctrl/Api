"""ordi growth commands: expiring plans, funnel, inactivity, limits, revenue, costs and CSV exports.

Everything here is read-only.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

from app.admin.core import (
    Abort, _ago, _aware, _count, _date, _money, _short, command, find_merchant, parse_int,
)
from app.core import billing_plans
from app.models.billing import BillingPayment
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.risk_model import AIReview
from app.models.whatsapp_message import WhatsAppMessage
from app.services import usage_service

UTC = timezone.utc

# Cost model (variable costs only). Change here when the rates change.
USD_TO_DZD = 135
WHATSAPP_USD_PER_MESSAGE = 0.004
AI_USD_PER_MILLION_TOKENS = 0.003
FREE = billing_plans.FREE_PLAN_CODE


def _plan_label(m: Merchant) -> str:
    return billing_plans.plan_name(m.plan_code) if m.plan_code != FREE else "Free"


# ---- expiring ---------------------------------------------------------------
@command('expiring', 'expiring [days]', 'paid plans that end soon (default 7 days) and ones that just ended',
         group='Growth', args=(0, 1),
         details='ordi expiring\nordi expiring 30')
def expiring(ctx, days: str | None = None) -> None:
    n = parse_int(days, 7, 1, 90, "days")
    p, o, now = ctx.p, ctx.out, ctx.now
    soon = (ctx.db.query(Merchant).filter(
        Merchant.plan_code != FREE, Merchant.plan_expires_at > now,
        Merchant.plan_expires_at <= now + timedelta(days=n)).order_by(Merchant.plan_expires_at).all())
    ended = (ctx.db.query(Merchant).filter(
        Merchant.plan_code != FREE, Merchant.plan_expires_at <= now,
        Merchant.plan_expires_at >= now - timedelta(days=7)).order_by(Merchant.plan_expires_at.desc()).all())
    o(p.bold(f"Plans ending in the next {n} days"))
    if not soon:
        o("  none")
    for m in soon:
        left = max(0, (_aware(m.plan_expires_at) - now).days)
        o(f"  {p.cyan(_short(m.id)):8}  {m.email:34} {_plan_label(m):9} {_date(m.plan_expires_at)}  in {left} days")
    if ended:
        o(p.bold("Ended recently (last 7 days)"))
        for m in ended:
            gone = (now - _aware(m.plan_expires_at)).days
            o(f"  {p.cyan(_short(m.id)):8}  {m.email:34} {_plan_label(m):9} {_date(m.plan_expires_at)}  "
              + p.yellow(f"{gone} days ago"))


# ---- funnel -----------------------------------------------------------------
@command('funnel', 'funnel [days]', 'sign-up funnel of merchants created in the last N days (default 30)',
         group='Growth', args=(0, 1),
         details='ordi funnel\nordi funnel 90')
def funnel(ctx, days: str | None = None) -> None:
    n = parse_int(days, 30, 1, 365, "days")
    db, p, o = ctx.db, ctx.p, ctx.out
    since = ctx.now - timedelta(days=n)
    created = db.query(Merchant).filter(Merchant.created_at >= since).order_by(Merchant.created_at.desc()).all()
    by_id = {m.id: m for m in created}
    ids = list(by_id)

    def order_ids(env: str) -> set:
        if not ids:
            return set()
        return {r[0] for r in db.query(Order.merchant_id).filter(
            Order.merchant_id.in_(ids), Order.environment == env).distinct().all()}

    def paid_ids(live: bool) -> set:
        if not ids:
            return set()
        return {r[0] for r in db.query(BillingPayment.merchant_id).filter(
            BillingPayment.merchant_id.in_(ids), BillingPayment.status == "paid",
            BillingPayment.livemode.is_(live)).distinct().all()}

    s0 = set(ids)
    s1 = {i for i in s0 if by_id[i].status == MerchantStatus.ACTIVE}
    s2 = s1 & order_ids("test")
    s3 = s2 & order_ids("live")
    paid_live, paid_test = paid_ids(True), paid_ids(False)
    s4 = s3 & paid_live
    steps = [("created", s0), ("active", s1), ("test order", s2), ("live order", s3), ("paid (live)", s4)]
    o(p.bold(f"Funnel: merchants created in the last {n} days"))
    total = len(s0)
    for label, s in steps:
        pct = f"{100 * len(s) // total}%" if total else "-"
        o(f"  {label:12} {len(s):5}  {pct:>5}")
    o(p.dim(f"  {'paid (test)':12} {len(s3 & paid_test):5}  {'':>5}   (test-mode payments, not counted above)"))
    for (label, s), (nxt, nxt_set) in zip(steps, steps[1:]):
        stuck = [by_id[i] for i in by_id if i in s and i not in nxt_set]
        if not stuck:
            continue
        o(p.bold(f"Stuck after {label} (not reached {nxt}): {len(stuck)}"))
        for m in stuck[:10]:
            o(f"  {p.cyan(_short(m.id)):8}  {m.email:34} {_date(m.created_at)}")
        if len(stuck) > 10:
            o(p.dim(f"  ... and {len(stuck) - 10} more"))


# ---- inactive ---------------------------------------------------------------
@command('inactive', 'inactive [days]', 'active merchants with no live order in N days (default 14)',
         group='Growth', args=(0, 1),
         details='ordi inactive\nordi inactive 30')
def inactive(ctx, days: str | None = None) -> None:
    n = parse_int(days, 14, 1, 365, "days")
    db, p, o, now = ctx.db, ctx.p, ctx.out, ctx.now
    cutoff = now - timedelta(days=n)
    last = {mid: ts for mid, ts in db.query(Order.merchant_id, func.max(Order.created_at)).filter(
        Order.environment == "live").group_by(Order.merchant_id).all()}
    rows = db.query(Merchant).filter(Merchant.status == MerchantStatus.ACTIVE).order_by(Merchant.created_at).all()
    had = sorted([m for m in rows if m.id in last and _aware(last[m.id]) < cutoff], key=lambda m: _aware(last[m.id]))
    never = [m for m in rows if m.id not in last]
    o(p.bold(f"Had live orders before, none in {n} days: {len(had)}"))
    for m in had[:50]:
        o(f"  {p.cyan(_short(m.id)):8}  {m.email:34} last {_ago(last[m.id], now):13} {_plan_label(m)}")
    o(p.bold(f"Never had a live order: {len(never)}"))
    for m in never[:50]:
        o(f"  {p.cyan(_short(m.id)):8}  {m.email:34} {'never':18} {_plan_label(m)}   "
          + p.dim(f"joined {_date(m.created_at)}"))
    if len(had) > 50 or len(never) > 50:
        o(p.dim("(first 50 of each section shown)"))


# ---- near-limit -------------------------------------------------------------
@command('near-limit', 'near-limit [pct]', 'merchants who used pct% of their live-order limit (default 80)',
         group='Growth', args=(0, 1),
         details='ordi near-limit\nordi near-limit 95')
def near_limit(ctx, pct: str | None = None) -> None:
    n = parse_int(pct, 80, 1, 100, "pct")
    db, p, o, now = ctx.db, ctx.p, ctx.out, ctx.now
    rows = []
    for m in db.query(Merchant).filter(Merchant.status == MerchantStatus.ACTIVE).all():
        limit = usage_service._effective_limit(m, now)
        if limit <= 0:
            continue
        start, _end = usage_service.period_bounds(m, now)
        used = usage_service._orders_used(db, m.id, start)
        if used * 100 >= n * limit:
            rows.append((used * 100 / limit, used, limit, m))
    rows.sort(key=lambda r: -r[0])
    if not rows:
        o(f"no merchant is at {n}% or more of their limit")
        return
    o(p.bold(f"{'id':8}  {'email':34} {'used/limit':>11} {'%':>5}  {'credits':>7}  plan"))
    for ratio, used, limit, m in rows:
        credits = usage_service.credit_balance(db, m.id, now)["remaining"]
        cell = f"{used}/{limit}"
        cell = p.red(f"{cell:>11}") if used >= limit else p.yellow(f"{cell:>11}")
        o(f"{p.cyan(_short(m.id)):8}  {m.email:34} {cell} {int(ratio):>4}%  {credits:>7}  {_plan_label(m)}")
    o(p.dim(f"{len(rows)} merchants"))


# ---- revenue ----------------------------------------------------------------
def _month_start(dt: datetime, back: int) -> datetime:
    index = dt.year * 12 + dt.month - 1 - back
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)


@command('revenue', 'revenue [months]', 'paid revenue per month (live mode) and MRR now (default 6 months)',
         group='Growth', args=(0, 1),
         details='ordi revenue\nordi revenue 12')
def revenue(ctx, months: str | None = None) -> None:
    n = parse_int(months, 6, 1, 24, "months")
    db, p, o, now = ctx.db, ctx.p, ctx.out, ctx.now
    start = _month_start(now, n - 1)
    pays = db.query(BillingPayment).filter(BillingPayment.status == "paid", BillingPayment.paid_at >= start).all()
    live: dict = {}
    test_total = 0
    for x in pays:
        if not x.livemode:
            test_total += x.amount_dzd
            continue
        paid = _aware(x.paid_at)
        row = live.setdefault((paid.year, paid.month), [0, 0, 0, 0])
        row[0] += x.amount_dzd
        row[1 if x.kind == "subscription" else 2] += x.amount_dzd
        row[3] += 1
    o(p.bold(f"{'month':8} {'total':>14} {'plans':>14} {'credits':>14} {'payments':>9}"))
    for back in range(n):
        m = _month_start(now, back)
        t, sub, cred, c = live.get((m.year, m.month), [0, 0, 0, 0])
        o(f"{m.strftime('%Y-%m'):8} {_money(t):>14} {_money(sub):>14} {_money(cred):>14} {c:>9}")
    mrr = 0
    active = db.query(Merchant).filter(Merchant.plan_code != FREE, Merchant.plan_expires_at > now).all()
    for m in active:
        plan = billing_plans.PAID_PLANS.get(m.plan_code)
        if plan is None:
            continue
        mrr += plan.price_for("year") / 12 if m.plan_interval == "year" else plan.monthly_price_dzd
    o(p.bold(f"MRR now: {_money(round(mrr))}") + f"  ({len(active)} active paid plans)")
    o(p.dim(f"test-mode payments in this window (not counted): {_money(test_total)}"))


# ---- costs ------------------------------------------------------------------
@command('costs', 'costs [m] [days]', 'WhatsApp and AI costs against what merchants paid (default 30 days)',
         group='Growth', args=(0, 2),
         details=('ordi costs            top 20 merchants by cost, last 30 days\n'
                  'ordi costs 90         last 90 days\nordi costs f054 60    one merchant, 60 days'))
def costs(ctx, *args: str) -> None:
    db, p, o, now = ctx.db, ctx.p, ctx.out, ctx.now
    args = list(args)
    merchant = None
    if args and not args[0].isdigit():
        merchant = find_merchant(db, args.pop(0))
    if len(args) > 1:
        raise Abort("usage: costs [m] [days]")
    n = parse_int(args[0] if args else None, 30, 1, 365, "days")
    since = now - timedelta(days=n)

    def scoped(q, col):
        return q.filter(col == merchant.id) if merchant else q

    msgs = dict(scoped(db.query(WhatsAppMessage.merchant_id, func.count(WhatsAppMessage.id)).filter(
        WhatsAppMessage.sent_at >= since, WhatsAppMessage.environment == "live"),
        WhatsAppMessage.merchant_id).group_by(WhatsAppMessage.merchant_id).all())
    toks = dict(scoped(db.query(AIReview.merchant_id, func.coalesce(
        func.sum(func.coalesce(AIReview.prompt_tokens, 0) + func.coalesce(AIReview.completion_tokens, 0)), 0)
    ).filter(AIReview.created_at >= since), AIReview.merchant_id).group_by(AIReview.merchant_id).all())
    orders = dict(scoped(db.query(Order.merchant_id, func.count(Order.id)).filter(
        Order.environment == "live", Order.created_at >= since), Order.merchant_id).group_by(Order.merchant_id).all())
    paid = dict(scoped(db.query(BillingPayment.merchant_id, func.coalesce(func.sum(BillingPayment.amount_dzd), 0)).filter(
        BillingPayment.status == "paid", BillingPayment.livemode.is_(True), BillingPayment.paid_at >= since),
        BillingPayment.merchant_id).group_by(BillingPayment.merchant_id).all())

    def cost_dzd(mid) -> float:
        usd = msgs.get(mid, 0) * WHATSAPP_USD_PER_MESSAGE + int(toks.get(mid, 0)) / 1e6 * AI_USD_PER_MILLION_TOKENS
        return usd * USD_TO_DZD

    ids = [merchant.id] if merchant else list(set(msgs) | set(toks) | set(orders) | set(paid))
    ids.sort(key=lambda i: -cost_dzd(i))
    names = {m.id: m.email for m in db.query(Merchant).filter(Merchant.id.in_(ids)).all()} if ids else {}
    o(p.bold(f"Variable costs, last {n} days") + p.dim(
        f"  (WhatsApp ${WHATSAPP_USD_PER_MESSAGE}/message, AI ${AI_USD_PER_MILLION_TOKENS}/1M tokens, "
        f"USD_TO_DZD = {USD_TO_DZD}, a fixed constant in growth.py)"))
    o(p.bold(f"{'id':8}  {'email':34} {'msgs':>6} {'tokens':>9} {'cost':>10} {'orders':>6} {'paid':>12} {'margin':>12}"))
    totals = [0, 0, 0.0, 0, 0]
    for mid in ids[:20]:
        cost, paid_dzd = cost_dzd(mid), int(paid.get(mid, 0))
        margin = paid_dzd - cost
        o(f"{p.cyan(_short(mid)):8}  {names.get(mid, '-'):34} {msgs.get(mid, 0):>6} {int(toks.get(mid, 0)):>9} "
          f"{round(cost):>6} DZD {orders.get(mid, 0):>6} {_money(paid_dzd):>12} "
          + (p.green if margin >= 0 else p.red)(f"{_money(round(margin)):>12}"))
    for mid in ids:
        totals[0] += msgs.get(mid, 0)
        totals[1] += int(toks.get(mid, 0))
        totals[2] += cost_dzd(mid)
        totals[3] += orders.get(mid, 0)
        totals[4] += int(paid.get(mid, 0))
    if len(ids) > 1:
        o(p.bold(f"total ({len(ids)} merchants): {totals[0]} messages, {totals[1]:,} tokens, "
                 f"cost {_money(round(totals[2]))}, paid {_money(totals[4])}, margin {_money(round(totals[4] - totals[2]))}"))
    if not ids:
        o("no activity in this window")


# ---- export -----------------------------------------------------------------
def _csv_lines(header: list[str], rows) -> list[str]:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue().splitlines()


def _iso(dt: datetime | None) -> str:
    return _aware(dt).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else ""


@command('export', 'export <merchants|payments>', 'CSV of all merchants or all payments, to stdout',
         group='Growth', args=(1, 1),
         details='ordi export payments > payments.csv\nordi export merchants > merchants.csv')
def export(ctx, kind: str) -> None:
    db = ctx.db
    if kind == "merchants":
        live = dict(db.query(Order.merchant_id, func.count(Order.id)).filter(
            Order.environment == "live").group_by(Order.merchant_id).all())
        rows = [(str(m.id), m.email, m.name, m.status.value, m.plan_code, _iso(m.plan_expires_at),
                 _iso(m.created_at), live.get(m.id, 0))
                for m in db.query(Merchant).order_by(Merchant.created_at).all()]
        lines = _csv_lines(["id", "email", "name", "status", "plan", "plan_expires_at", "created_at",
                            "live_orders_total"], rows)
    elif kind == "payments":
        q = (db.query(BillingPayment, Merchant.email).join(Merchant, Merchant.id == BillingPayment.merchant_id)
             .order_by(BillingPayment.created_at))
        rows = [(_iso(x.created_at), email, x.kind, x.product_code, x.interval or "", x.amount_dzd, x.status,
                 x.payment_method, "true" if x.livemode else "false", _iso(x.paid_at)) for x, email in q.all()]
        lines = _csv_lines(["created_at", "email", "kind", "product", "interval", "amount_dzd", "status",
                            "method", "livemode", "paid_at"], rows)
    else:
        raise Abort("export what? use: merchants or payments")
    for line in lines:
        ctx.out(line)
