"""ordi merchant commands: overview, merchant lookups and the core changes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_

from app.admin.core import (
    Abort, _ago, _aware, _count, _date, _money, _short, _stamp, command, find_key, find_merchant,
)
from app.core import billing_plans
from app.models.api_key import ApiKey
from app.models.audit_log import AuditLog
from app.models.billing import BillingPayment, CreditLot
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.risk_assessment import RiskAssessment
from app.models.shipment import Shipment
from app.models.store import Store
from app.models.store_integration import StoreIntegration
from app.models.store_order_backlog import StoreOrderBacklog
from app.models.webhook_delivery import WebhookDelivery
from app.services import usage_service

UTC = timezone.utc


# ---- overview --------------------------------------------------------------
@command('stats', 'stats', 'overview: merchants, plans, orders, revenue', group='Overview', args=(0, 0))
def stats(ctx) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    now = datetime.now(UTC)
    day, week, month = now - timedelta(days=1), now - timedelta(days=7), now - timedelta(days=30)
    by_status = dict(db.query(Merchant.status, func.count(Merchant.id)).group_by(Merchant.status).all())
    total = sum(by_status.values())
    new_week = _count(db.query(func.count(Merchant.id)).filter(Merchant.created_at >= week))
    o(p.bold("Merchants"))
    o(f"  {total} total   {p.green(by_status.get(MerchantStatus.ACTIVE, 0))} active   "
      f"{p.yellow(by_status.get(MerchantStatus.PENDING, 0))} pending   "
      f"{p.red(by_status.get(MerchantStatus.SUSPENDED, 0))} suspended   +{new_week} this week")
    paid = (db.query(Merchant.plan_code, func.count(Merchant.id))
            .filter(Merchant.plan_code != billing_plans.FREE_PLAN_CODE, Merchant.plan_expires_at > now)
            .group_by(Merchant.plan_code).all())
    plans = "   ".join(f"{billing_plans.plan_name(c)} {n}" for c, n in sorted(paid)) or "none"
    o(f"  paid plans: {plans}")

    def orders(since, env="live"):
        return _count(db.query(func.count(Order.id)).filter(Order.environment == env, Order.created_at >= since))
    o(p.bold("Orders (live)"))
    o(f"  24h {orders(day)}   7d {orders(week)}   30d {orders(month)}   "
      + p.dim(f"(test 7d: {orders(week, 'test')})"))
    active_7d = _count(db.query(func.count(func.distinct(Order.merchant_id)))
                       .filter(Order.environment == "live", Order.created_at >= week))
    o(f"  merchants with live orders in 7d: {active_7d}")

    def revenue(since, live):
        return db.query(func.coalesce(func.sum(BillingPayment.amount_dzd), 0)).filter(
            BillingPayment.status == "paid", BillingPayment.livemode.is_(live),
            BillingPayment.paid_at >= since).scalar()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    o(p.bold("Revenue (paid, live mode)"))
    o(f"  this month {_money(revenue(month_start, True))}   last 30d {_money(revenue(month, True))}   "
      + p.dim(f"(test mode 30d: {_money(revenue(month, False))})"))
    pending = _count(db.query(func.count(BillingPayment.id)).filter(
        BillingPayment.status == "pending", BillingPayment.created_at >= day))
    credits = db.query(func.coalesce(func.sum(CreditLot.remaining), 0)).filter(
        CreditLot.remaining > 0, CreditLot.expires_at > now).scalar()
    o(f"  checkouts pending (24h): {pending}   unused credits: {int(credits or 0):,}")

@command('health', 'health', 'containers, worker queues and stuck work', group='Overview', args=(0, 0))
def health(ctx) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    now = datetime.now(UTC)
    day = now - timedelta(days=1)

    def flag(n: int, warn: int = 1) -> str:
        return p.red(n) if n >= warn else p.green(n)
    o(p.bold("Queues"))
    wh_pending = _count(db.query(func.count(WebhookDelivery.id)).filter(
        WebhookDelivery.status.in_(("pending", "processing"))))
    wh_failed = _count(db.query(func.count(WebhookDelivery.id)).filter(
        WebhookDelivery.status == "failed", WebhookDelivery.created_at >= day))
    o(f"  merchant webhooks   waiting {flag(wh_pending, 50)}   failed 24h {flag(wh_failed)}")
    backlog = db.query(func.count(StoreOrderBacklog.id), func.min(StoreOrderBacklog.created_at)).filter(
        StoreOrderBacklog.resolved_at.is_(None)).one()
    oldest = f"   oldest {_ago(backlog[1], now)}" if backlog[0] else ""
    o(f"  store order backlog {flag(int(backlog[0]), 20)} unresolved{oldest}")
    ships = dict(db.query(Shipment.status, func.count(Shipment.id)).filter(
        Shipment.status.in_(("pending_dispatch", "dispatch_failed"))).group_by(Shipment.status).all())
    holds = db.query(Shipment.hold_reason, func.count(Shipment.id)).filter(
        Shipment.status == "pending_dispatch", Shipment.hold_reason.isnot(None)).group_by(Shipment.hold_reason).all()
    held = sum(n for _, n in holds)
    o(f"  shipments           to dispatch {ships.get('pending_dispatch', 0) - held}   held {held}   "
      f"dispatch failed {flag(ships.get('dispatch_failed', 0))}")
    for reason, n in sorted(holds, key=lambda r: -r[1]):
        o(p.dim(f"      held: {reason} {n}"))
    o(p.bold("Activity"))
    last_live = db.query(func.max(Order.created_at)).filter(Order.environment == "live").scalar()
    last_any = db.query(func.max(Order.created_at)).scalar()
    last_event = db.query(func.max(StoreIntegration.last_event_at)).scalar()
    o(f"  last live order {_ago(last_live, now)}   last order {_ago(last_any, now)}   "
      f"last store webhook {_ago(last_event, now)}")

# ---- merchants -------------------------------------------------------------
@command('list', 'list [text]', 'merchants, newest first', group='Merchants', args=(0, 1),
         details='ordi list            last 50 merchants\nordi list gmail      search name and email')
def list_merchants(ctx, text: str | None = None) -> None:
    q = ctx.db.query(Merchant)
    if text:
        like = f"%{text.lower()}%"
        q = q.filter(or_(func.lower(Merchant.name).like(like), func.lower(Merchant.email).like(like)))
    rows = q.order_by(Merchant.created_at.desc()).limit(50).all()
    if not rows:
        ctx.out("no merchants")
        return
    ctx.out(ctx.p.bold(f"{'id':8}  {'plan':8}  {'status':9}  {'created':10}  email / name"))
    for m in rows:
        ctx.out(f"{ctx.p.cyan(_short(m.id)):8}  {m.plan_code:8}  {ctx.p.status(m.status.value, 9)}  "
                 f"{_date(m.created_at):10}  {m.email}  {ctx.p.dim('(' + m.name + ')')}")
    ctx.out(ctx.p.dim(f"{len(rows)} shown" + (" (first 50 - add text to narrow)" if len(rows) == 50 else "")))

@command('show', 'show <m>', 'one merchant: plan, usage, credits, stores, payments', group='Merchants', args=(1, 1),
         details='ordi show f054')
def show(ctx, ref: str) -> None:
    m = find_merchant(ctx.db, ref)
    p, o = ctx.p, ctx.out
    now = datetime.now(UTC)
    period_start, period_end = usage_service.period_bounds(m, now)
    used = usage_service._orders_used(ctx.db, m.id, period_start)
    limit = usage_service._effective_limit(m, now)
    credits = usage_service.credit_balance(ctx.db, m.id, now)
    stores = ctx.db.query(Store).filter(Store.merchant_id == m.id).all()
    conns = ctx.db.query(StoreIntegration).filter(StoreIntegration.merchant_id == m.id,
                                                   StoreIntegration.is_active.is_(True)).count()
    keys = ctx.db.query(ApiKey).filter(ApiKey.merchant_id == m.id, ApiKey.is_active.is_(True)).count()
    last_order = ctx.db.query(func.max(Order.created_at)).filter(Order.merchant_id == m.id).scalar()
    total_live = _count(ctx.db.query(func.count(Order.id)).filter(
        Order.merchant_id == m.id, Order.environment == "live"))
    o(p.bold(f"{m.name}  <{m.email}>"))
    o(f"  id       {m.id}")
    o(f"  status   {p.status(m.status.value)}    created {_date(m.created_at)}    "
      f"category {m.primary_business_category}")
    plan = billing_plans.plan_name(m.plan_code)
    if usage_service.plan_is_active(m, now):
        days = (_aware(m.plan_expires_at) - now).days
        plan += f" ({m.plan_interval or 'month'}) until {_date(m.plan_expires_at)} - {days} days left"
    elif m.plan_code != billing_plans.FREE_PLAN_CODE:
        plan += p.yellow(" (ended)")
    o(f"  plan     {plan}")
    bar = f"{used}/{limit}"
    o(f"  orders   {p.red(bar) if limit and used >= limit else bar} live this period "
      f"({_date(period_start)} -> {_date(period_end)})   {total_live} live ever, last {_ago(last_order, now)}")
    o(f"  credits  {credits['remaining']}" + (f", next expiry {_date(credits['next_expiry'])}"
                                               if credits["remaining"] else ""))
    o(f"  stores   {len([s for s in stores if s.is_active])} active / {len(stores)}    "
      f"connections {conns}    active API keys {keys}")
    o(f"  settings shadow mode {'on' if m.is_shadow_mode_enabled else 'off'}    "
      f"whatsapp confirm {'on' if m.whatsapp_confirmation_enabled else 'off'}")
    pays = (ctx.db.query(BillingPayment).filter(BillingPayment.merchant_id == m.id)
            .order_by(BillingPayment.created_at.desc()).limit(5).all())
    if pays:
        o("  payments")
        for x in pays:
            o(f"    {_date(x.created_at)}  {p.status(x.status, 8)} {x.product_code:13} {_money(x.amount_dzd):>11}"
              f"{'' if x.livemode else p.dim('  (test)')}")
    notes_for = _notes_hook()
    if notes_for is not None:
        notes = notes_for(ctx.db, m.id, 3)
        if notes:
            o("  notes")
            for created_at, by, body in notes:
                o(f"    {_date(created_at)}  {by:10} {body}")


def _notes_hook():
    """support.notes_for when the support module is installed (it owns the admin_notes table)."""
    try:
        from app.admin.support import notes_for
    except ImportError:
        return None
    return notes_for


@command('orders', 'orders <m> [n]', 'latest orders of a merchant (default 15)', group='Merchants', args=(1, 2),
         details='ordi orders f054 40')
def orders(ctx, ref: str, n: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    try:
        limit = max(1, min(100, int(n))) if n else 15
    except ValueError:
        raise Abort("n must be a number")
    rows = (ctx.db.query(Order).filter(Order.merchant_id == m.id)
            .order_by(Order.created_at.desc()).limit(limit).all())
    if not rows:
        ctx.out("no orders")
        return
    ids = [r.id for r in rows]
    risk = {}
    for a in (ctx.db.query(RiskAssessment).filter(RiskAssessment.order_id.in_(ids))
              .order_by(RiskAssessment.created_at.asc()).all()):
        risk[a.order_id] = a  # the latest wins
    ctx.out(ctx.p.bold(f"{'date':16}  {'env':4}  {'status':10}  {'risk':12}  {'total':>12}  {'source':11}  "
                         f"external id / customer"))
    for r in rows:
        a = risk.get(r.id)
        decision = a.decision.value if a else "-"
        score = f"{decision} {a.score}" if a else "-"
        ctx.out(f"{_stamp(r.created_at):16}  {r.environment:4}  {ctx.p.status(r.status.value, 10)}  "
                 f"{ctx.p.status(decision, 12, score)}  "
                 f"{_money(r.total_amount):>12}  {r.source[:11]:11}  {r.external_order_id[:20]}  "
                 f"{ctx.p.dim(r.first_name)}")

@command('stores', 'stores <m>', 'stores and their store connections', group='Merchants', args=(1, 1),
         details='ordi stores f054')
def stores(ctx, ref: str) -> None:
    m = find_merchant(ctx.db, ref)
    now = datetime.now(UTC)
    stores = ctx.db.query(Store).filter(Store.merchant_id == m.id).order_by(Store.created_at.asc()).all()
    conns = ctx.db.query(StoreIntegration).filter(StoreIntegration.merchant_id == m.id).all()
    if not stores:
        ctx.out("no stores")
    for s in stores:
        state = "active" if s.is_active else "inactive"
        ctx.out(f"{ctx.p.cyan(_short(s.id))}  {ctx.p.status(state, 8)}  {s.name}  {ctx.p.dim(s.slug)}")
        for c in [c for c in conns if c.store_id == s.id]:
            cs = "active" if c.is_active else "off"
            ctx.out(f"    {c.platform:12} {ctx.p.status(cs, 6)}  {c.display_name[:30]:30}  "
                     f"last order webhook {_ago(c.last_event_at, now)}")

@command('payments', 'payments [m]', 'latest payments, all merchants or one', group='Merchants', args=(0, 1),
         details='ordi payments\nordi payments f054')
def payments(ctx, ref: str | None = None) -> None:
    q = ctx.db.query(BillingPayment, Merchant.email).join(Merchant, Merchant.id == BillingPayment.merchant_id)
    if ref:
        q = q.filter(BillingPayment.merchant_id == find_merchant(ctx.db, ref).id)
    rows = q.order_by(BillingPayment.created_at.desc()).limit(25).all()
    if not rows:
        ctx.out("no payments")
        return
    ctx.out(ctx.p.bold(f"{'date':16}  {'status':8}  {'product':13}  {'amount':>11}  {'method':9}  mode  merchant"))
    for x, email in rows:
        ctx.out(f"{_stamp(x.created_at):16}  {ctx.p.status(x.status, 8)}  {x.product_code:13}  "
                 f"{_money(x.amount_dzd):>11}  {x.payment_method[:9]:9}  {'live' if x.livemode else 'test'}  {email}")

@command('keys', 'keys <m>', 'API keys of a merchant', group='Merchants', args=(1, 1),
         details='ordi keys f054')
def keys(ctx, ref: str) -> None:
    m = find_merchant(ctx.db, ref)
    rows = ctx.db.query(ApiKey).filter(ApiKey.merchant_id == m.id).order_by(ApiKey.created_at.desc()).all()
    if not rows:
        ctx.out("no API keys")
        return
    ctx.out(ctx.p.bold(f"{'id':8}  {'env':4}  {'kind':8}  {'state':7}  {'last used':10}  name"))
    for k in rows:
        state = "active" if k.is_active else "revoked"
        ctx.out(f"{ctx.p.cyan(_short(k.id)):8}  {k.environment:4}  {k.key_kind:8}  "
                 f"{ctx.p.status(state, 7)}  {_date(k.last_used_at):10}  {k.name}")

@command('log', 'log [m]', 'admin actions (who, when, what, why)', group='Merchants', args=(0, 1),
         details='ordi log\nordi log f054')
def log(ctx, ref: str | None = None) -> None:
    q = ctx.db.query(AuditLog).filter(AuditLog.action.like("admin.%"))
    if ref:
        if "@" in ref:
            # Merchant email, or a dashboard user's email (Control Plane actions).
            found = ctx.db.query(Merchant).filter(func.lower(Merchant.email) == ref.lower()).first()
            targets = [ref.lower()] + ([str(found.id)] if found else [])
            q = q.filter(AuditLog.resource_id.in_(targets))
        else:
            q = q.filter(AuditLog.resource_id == str(find_merchant(ctx.db, ref).id))
    rows = q.order_by(AuditLog.created_at.desc()).limit(40).all()
    if not rows:
        ctx.out("no admin actions yet")
        return
    for e in rows:
        meta = dict(e.metadata_json or {})
        by, reason = meta.pop("by", "?"), meta.pop("reason", "")
        target = meta.pop("email", None) or (e.resource_id if "@" in (e.resource_id or "") else _short(e.resource_id))
        detail = " ".join(f"{k}={v}" for k, v in meta.items())
        ctx.out(f"{_stamp(e.created_at)}  {by:12} {ctx.p.cyan(e.action[6:]):12}  {target}  {detail}  "
                 f"{ctx.p.dim(chr(34) + reason + chr(34))}")

# ---- writes ----------------------------------------------------------------
@command('credit', 'credit <m> <n> [days]', 'add credits (negative removes), valid 365 days by default', group='Change', args=(2, 3),
         details='ordi credit f054 500\nordi credit f054 500 90 -r "launch gift"\nordi credit f054 -500', writes=True)
def credit(ctx, ref: str, amount: str, days: str | None = None, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    try:
        n = int(amount)
        valid_days = int(days) if days else billing_plans.CREDIT_VALIDITY_DAYS
    except ValueError:
        raise Abort("credits and days must be whole numbers")
    if n == 0 or abs(n) > 100_000:
        raise Abort("credits must be between 1 and 100000 (negative to remove)")
    if not 1 <= valid_days <= 3650:
        raise Abort("days must be between 1 and 3650")
    now = datetime.now(UTC)
    before = usage_service.credit_balance(ctx.db, m.id, now)["remaining"]
    if n < 0 and -n > before:
        raise Abort(f"merchant has only {before} credits")
    after = before + n
    line = (f"add {n} credits, valid {valid_days} days" if n > 0 else f"remove {-n} credits")
    reason = ctx.confirm([f"{m.email}: {line}", f"  credits {before} -> {after}"], reason)
    if n > 0:
        ctx.db.add(CreditLot(merchant_id=m.id, payment_id=None, quantity=n, remaining=n,
                              expires_at=now + timedelta(days=valid_days)))
    else:
        # Take back from manual grants first, then from the lots that expire last.
        left = -n
        lots = (usage_service._live_lots(ctx.db, m.id, now)
                .order_by(CreditLot.payment_id.isnot(None), CreditLot.expires_at.desc())
                .with_for_update().all())
        for lot in lots:
            take = min(left, lot.remaining)
            lot.remaining -= take
            left -= take
            if not left:
                break
    ctx.audit("credits", m, reason, change=n, before=before, after=after,
                **({"days": valid_days} if n > 0 else {}))
    ctx.db.commit()
    ctx.done(f"{m.email} now has {after} credits")

@command('plan', 'plan <m> <plan> [months]', 'give or extend a plan: starter, pro, business; or end it: free', group='Change', args=(2, 3),
         details='ordi plan f054 pro 3\nordi plan f054 free', writes=True)
def plan(ctx, ref: str, code: str, months: str | None = None, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    code = code.lower()
    now = datetime.now(UTC)
    active = usage_service.plan_is_active(m, now)
    before = f"{billing_plans.plan_name(m.plan_code)} until {_date(m.plan_expires_at)}" if active else "Free"
    if code == billing_plans.FREE_PLAN_CODE:
        if not active and m.plan_code == billing_plans.FREE_PLAN_CODE:
            raise Abort("merchant is already on the free plan")
        reason = ctx.confirm([f"{m.email}: end the paid plan now", f"  plan {before} -> Free"], reason)
        m.plan_expires_at = now - timedelta(seconds=1)
        usage_service.expire_plan_if_due(ctx.db, m, now)
        ctx.audit("plan", m, reason, before=before, after="free")
        ctx.db.commit()
        ctx.done(f"{m.email} is on the free plan")
        return
    plan = billing_plans.PAID_PLANS.get(code)
    if plan is None:
        raise Abort(f"unknown plan {code} - use starter, pro, business or free")
    try:
        n = int(months) if months else 1
    except ValueError:
        raise Abort("months must be a whole number")
    if not 1 <= n <= 24:
        raise Abort("months must be between 1 and 24")
    renew = active and m.plan_code == plan.code
    start = _aware(m.plan_expires_at) if renew else now
    expires = usage_service.add_months(start, n)
    lines = [f"{m.email}: {'extend' if renew else 'give'} {plan.name} for {n} month(s)",
             f"  plan {before} -> {plan.name} until {_date(expires)}"]
    if active and not renew:
        lines.append(ctx.p.yellow(
            f"  warning: the remaining {billing_plans.plan_name(m.plan_code)} time is replaced, not carried"))
    reason = ctx.confirm(lines, reason)
    if not renew:
        m.plan_code = plan.code
        m.plan_interval = "month"
        m.plan_started_at = now
        m.quota_period_start = now
    m.plan_expires_at = expires
    m.monthly_order_limit = plan.monthly_order_limit
    if plan.limits.shipping:
        from app.services.billing.service import _release_plan_holds
        _release_plan_holds(ctx.db, m.id, now)
    ctx.audit("plan", m, reason, before=before, after=f"{plan.code} until {_date(expires)}", months=n)
    ctx.db.commit()
    ctx.done(f"{m.email} has {plan.name} until {_date(expires)}")

@command('suspend', 'suspend <m>', 'block a merchant: API keys, dashboard data and store orders refused', group='Change', args=(1, 1),
         details='ordi suspend f054 -r "fraud"', writes=True)
def suspend(ctx, ref: str, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    if m.status == MerchantStatus.SUSPENDED:
        raise Abort("merchant is already suspended")
    reason = ctx.confirm([
        f"{m.email}: suspend (status {m.status.value} -> suspended)",
        ctx.p.yellow("  every API key is refused, the dashboard shows no data,"),
        ctx.p.yellow("  and store webhooks are rejected (stores may retry, then give up)."),
    ], reason)
    before = m.status.value
    m.status = MerchantStatus.SUSPENDED
    ctx.audit("suspend", m, reason, before=before)
    ctx.db.commit()
    ctx.done(f"{m.email} is suspended - undo with: ordi activate {_short(m.id)}")

@command('activate', 'activate <m>', 'unblock a suspended (or pending) merchant', group='Change', args=(1, 1),
         details='ordi activate f054', writes=True)
def activate(ctx, ref: str, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    if m.status == MerchantStatus.ACTIVE:
        raise Abort("merchant is already active")
    reason = ctx.confirm([f"{m.email}: activate (status {m.status.value} -> active)"], reason)
    before = m.status.value
    m.status = MerchantStatus.ACTIVE
    ctx.audit("activate", m, reason, before=before)
    ctx.db.commit()
    ctx.done(f"{m.email} is active")

@command('revoke', 'revoke <m> <key>', 'revoke an API key', group='Change', args=(2, 2),
         details='ordi revoke f054 b841', writes=True)
def revoke(ctx, ref: str, key_ref: str, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    key = find_key(ctx.db, m, key_ref)
    if not key.is_active:
        raise Abort("this key is already revoked")
    lines = [f"{m.email}: revoke {key.environment} {key.key_kind} key {_short(key.id)} \"{key.name}\""]
    if key.key_kind == "system":
        lines.append(ctx.p.yellow("  warning: system keys are used by the dashboard itself"))
    reason = ctx.confirm(lines, reason)
    key.is_active = False
    ctx.audit("key_revoked", m, reason, key=_short(key.id), env=key.environment)
    ctx.db.commit()
    ctx.done("key revoked")




@command("_record", "_record <action> <target> [key=value...]", "audit an action done by the host wrapper",
         group="Server", args=(2, 8), writes=True, hidden=True)
def record(ctx, action: str, target: str, *pairs: str, reason: str | None = None) -> None:
    """The wrapper confirms host actions (restart, cleanup, backup) itself, then calls this with -r."""
    if not reason:
        raise Abort("_record needs -r reason")
    if not action.replace("_", "").isalpha() or len(action) > 40:
        raise Abort("bad action name")
    meta = {}
    for pair in pairs:
        key, _, value = pair.partition("=")
        if key:
            meta[key[:40]] = value[:200]
    ctx.audit(action.lower(), None, reason, resource_id=target[:255], **meta)
    ctx.db.commit()
