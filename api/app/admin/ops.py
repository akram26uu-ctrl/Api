"""ordi operations commands: queues, carriers, webhooks, emails and the few safe re-run actions."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse
from uuid import uuid4

from sqlalchemy import func, or_

from app.admin.core import (
    Abort, ago, command, find_by_prefix, find_merchant, mask_phone, parse_int, scrub_phones, short, stamp,
)
from app.core import billing_plans
from app.models.api_key import ApiKey
from app.models.billing import BillingPayment
from app.models.carrier_account import CarrierAccount
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.notification import Notification
from app.models.order import Order
from app.models.shipment import Shipment
from app.models.store_order_backlog import StoreOrderBacklog
from app.models.webhook_delivery import WebhookDelivery
from app.models.webhook_endpoint import WebhookEndpoint
from app.models.whatsapp_message import WhatsAppMessage
from app.services import usage_service
from app.services.billing.service import refresh_payment
from app.services.email import merchant_emails
from app.services.notification_service import notify

GROUP = "Operations"
EMAIL_MAX_AGE = timedelta(days=3)  # send_merchant_emails.py ignores older alerts

# Tests replace this with a fake Chargily client; None means the real one.
_chargily_client = None


# Holds that record a decision of the merchant or the risk engine; ordi never lifts them.
DECISION_HOLDS = ("review", "rejected", "awaiting_confirmation", "no_answer", "no_store")


def _cut(text, n: int = 70) -> str:
    text = scrub_phones(" ".join(str(text or "").split()))
    return text if len(text) <= n else text[: n - 1] + "…"


def _scope(ctx, q, column, ref):
    """Filter a query to one merchant when ``ref`` is given; returns (query, merchant|None)."""
    if ref is None:
        return q, None
    merchant = find_merchant(ctx.db, ref)
    return q.filter(column == merchant.id), merchant


# ---- shipments ------------------------------------------------------------------
def _shipment_rows(ctx, rows) -> None:
    o = ctx.out
    o(f"    {'id':8}  {'merchant':28} {'created':16} {'try':>3} {'carrier':10} last error")
    for s, email, carrier in rows:
        o(f"    {short(s.id):8}  {_cut(email, 28):28} {stamp(s.created_at):16} {s.attempts or 0:>3} "
          f"{(carrier or '-'):10} {_cut(s.last_error)}")


@command("shipments", "shipments [m]", "failed, held and stuck shipments", group=GROUP, args=(0, 1),
         details="ordi shipments\nordi shipments f054")
def shipments(ctx, ref: str | None = None) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out

    def base():
        q = (db.query(Shipment, Merchant.email, CarrierAccount.carrier_code)
             .join(Merchant, Merchant.id == Shipment.merchant_id)
             .outerjoin(CarrierAccount, CarrierAccount.id == Shipment.carrier_account_id))
        q, _ = _scope(ctx, q, Shipment.merchant_id, ref)
        return q

    failed = base().filter(Shipment.status == "dispatch_failed").order_by(Shipment.created_at.desc()).limit(30).all()
    o(p.bold(f"dispatch_failed ({len(failed)}, newest 30)"))
    _shipment_rows(ctx, failed) if failed else o("    none")

    held_q = base().filter(Shipment.status == "pending_dispatch", Shipment.hold_reason.isnot(None))
    groups = (db.query(Shipment.hold_reason, func.count(Shipment.id))
              .filter(Shipment.status == "pending_dispatch", Shipment.hold_reason.isnot(None)))
    if ref is not None:
        groups = groups.filter(Shipment.merchant_id == find_merchant(db, ref).id)
    groups = groups.group_by(Shipment.hold_reason).all()
    o("")
    o(p.bold("held (pending_dispatch with a hold)"))
    if groups:
        o("    " + "   ".join(f"{reason}: {n}" for reason, n in sorted(groups)))
        _shipment_rows(ctx, held_q.order_by(Shipment.created_at.desc()).limit(20).all())
    else:
        o("    none")

    cutoff = ctx.now - timedelta(hours=1)
    stuck = (base().filter(Shipment.status == "pending_dispatch", Shipment.hold_reason.is_(None),
                           Shipment.created_at < cutoff)
             .order_by(Shipment.created_at).limit(30).all())
    o("")
    o(p.bold(f"stuck (pending_dispatch, no hold, older than 1 h): {len(stuck)}"))
    _shipment_rows(ctx, stuck) if stuck else o("    none")


# ---- backlog --------------------------------------------------------------------
@command("backlog", "backlog [m]", "store orders waiting in the quota backlog", group=GROUP, args=(0, 1),
         details="ordi backlog\nordi backlog f054")
def backlog(ctx, ref: str | None = None) -> None:
    q = (ctx.db.query(StoreOrderBacklog, Merchant.email)
         .join(Merchant, Merchant.id == StoreOrderBacklog.merchant_id)
         .filter(StoreOrderBacklog.resolved_at.is_(None)))
    q, _ = _scope(ctx, q, StoreOrderBacklog.merchant_id, ref)
    rows = q.order_by(StoreOrderBacklog.created_at).limit(100).all()
    ctx.out(ctx.p.bold(f"unresolved backlog: {len(rows)}"))
    if not rows:
        return
    ctx.out(f"  {'id':8}  {'merchant':28} {'platform':12} {'order':20} {'reason':26} {'try':>3} {'next':16} age")
    for b, email in rows:
        ctx.out(f"  {short(b.id):8}  {_cut(email, 28):28} {b.platform[:12]:12} {_cut(b.external_order_id, 20):20} "
                f"{_cut(b.reason, 26):26} {b.attempts or 0:>3} {stamp(b.next_attempt_at):16} {ago(b.created_at, ctx.now)}")


# ---- whatsapp -------------------------------------------------------------------
@command("whatsapp", "whatsapp [days]", "WhatsApp confirmation messages: statuses and failures", group=GROUP,
         args=(0, 1), details="ordi whatsapp\nordi whatsapp 7")
def whatsapp(ctx, days: str | None = None) -> None:
    n = parse_int(days, 1, 1, 30, "days")
    db, p, o = ctx.db, ctx.p, ctx.out
    since = ctx.now - timedelta(days=n)
    window = WhatsAppMessage.created_at >= since
    by_status = dict(db.query(WhatsAppMessage.status, func.count(WhatsAppMessage.id)).filter(window)
                     .group_by(WhatsAppMessage.status).all())
    o(p.bold(f"WhatsApp messages, last {n} day(s): {sum(by_status.values())}"))
    o("  " + ("   ".join(f"{p.status(s)} {c}" for s, c in sorted(by_status.items())) or "none"))
    counts = {
        name: db.query(func.count(WhatsAppMessage.id)).filter(window, column.isnot(None)).scalar() or 0
        for name, column in (("sent", WhatsAppMessage.sent_at), ("delivered", WhatsAppMessage.delivered_at),
                             ("read", WhatsAppMessage.read_at), ("replied", WhatsAppMessage.replied_at))
    }
    o("  " + "   ".join(f"{k} {v}" for k, v in counts.items()))
    errors = (db.query(WhatsAppMessage.last_error, func.count(WhatsAppMessage.id), func.min(WhatsAppMessage.to_phone))
              .filter(window, WhatsAppMessage.status == "failed")
              .group_by(WhatsAppMessage.last_error).order_by(func.count(WhatsAppMessage.id).desc()).limit(10).all())
    o("")
    o(p.bold("failures by error (top 10)"))
    if not errors:
        o("  none")
    for error, c, sample in errors:
        o(f"  {c:>4}  {_cut(error or '(no error text)', 90)}   e.g. {mask_phone(sample)}")


# ---- emails ---------------------------------------------------------------------
@command("emails", "emails", "merchant emails that are due but not sent", group=GROUP, args=(0, 0))
def emails(ctx) -> None:
    p, o = ctx.p, ctx.out
    configured = merchant_emails.email_configured()
    o(f"SMTP configured: {p.green('yes') if configured else p.red('no - nothing is sent')}")
    rows = (ctx.db.query(Notification, Merchant.email)
            .join(Merchant, Merchant.id == Notification.merchant_id)
            .filter(Notification.emailed_at.is_(None), Notification.environment == "live",
                    Notification.notification_type.in_(merchant_emails.EMAIL_KINDS),
                    Notification.created_at < ctx.now - timedelta(minutes=15),
                    Notification.created_at >= ctx.now - EMAIL_MAX_AGE)
            .order_by(Notification.created_at).limit(50).all())
    o(p.bold(f"due but not emailed (older than 15 min, last 3 days): {len(rows)}"))
    for n, email in rows:
        o(f"  {_cut(email, 30):30} {n.notification_type:26} {stamp(n.created_at)}  {ago(n.created_at, ctx.now)}")


# ---- carriers -------------------------------------------------------------------
@command("carriers", "carriers [m]", "carrier accounts and their last error", group=GROUP, args=(0, 1),
         details="ordi carriers\nordi carriers f054")
def carriers(ctx, ref: str | None = None) -> None:
    q = (ctx.db.query(CarrierAccount, Merchant.email).join(Merchant, Merchant.id == CarrierAccount.merchant_id))
    q, _ = _scope(ctx, q, CarrierAccount.merchant_id, ref)
    rows = q.order_by(Merchant.email, CarrierAccount.carrier_code).limit(200).all()
    ctx.out(ctx.p.bold(f"carrier accounts: {len(rows)}"))
    for c, email in rows:
        ctx.out(f"  {_cut(email, 28):28} {c.carrier_code:12} {_cut(c.display_name, 20):20} {c.environment:5} "
                f"{ctx.p.status(c.status, 8)} sync {ago(c.last_sync_at, ctx.now):12} {_cut(c.last_error)}")


# ---- webhooks -------------------------------------------------------------------
@command("webhooks", "webhooks <m>", "a merchant's webhook endpoints and delivery results", group=GROUP,
         args=(1, 1), details="ordi webhooks f054")
def webhooks(ctx, ref: str) -> None:
    m = find_merchant(ctx.db, ref)
    p, o = ctx.p, ctx.out
    since = ctx.now - timedelta(days=7)
    endpoints = ctx.db.query(WebhookEndpoint).filter(WebhookEndpoint.merchant_id == m.id).order_by(
        WebhookEndpoint.created_at).all()
    o(p.bold(f"{m.email}: {len(endpoints)} webhook endpoint(s)"))
    for e in endpoints:
        stats = dict(ctx.db.query(WebhookDelivery.status, func.count(WebhookDelivery.id))
                     .filter(WebhookDelivery.endpoint_id == e.id, WebhookDelivery.created_at >= since)
                     .group_by(WebhookDelivery.status).all())
        pending = stats.get("pending", 0) + stats.get("processing", 0)
        host = urlparse(e.url).netloc or "-"
        o(f"  {short(e.id)}  {e.environment:5} {_cut(host, 36):36} {'active' if e.is_active else 'off':6} "
          f"{len(e.events or [])} events   7d: delivered {stats.get('delivered', 0)}, "
          f"failed {stats.get('failed', 0)}, pending {pending}")
        failures = (ctx.db.query(WebhookDelivery)
                    .filter(WebhookDelivery.endpoint_id == e.id, WebhookDelivery.status == "failed",
                            WebhookDelivery.created_at >= since)
                    .order_by(WebhookDelivery.created_at.desc()).limit(5).all())
        for f in failures:
            o(f"      failed {stamp(f.created_at)}  {_cut(f.last_error)}")


# ---- stale keys -----------------------------------------------------------------
@command("stale-keys", "stale-keys [days]", "active customer API keys not used for a long time", group=GROUP,
         args=(0, 1), details="ordi stale-keys\nordi stale-keys 180")
def stale_keys(ctx, days: str | None = None) -> None:
    n = parse_int(days, 90, 7, 3650, "days")
    cutoff = ctx.now - timedelta(days=n)
    rows = (ctx.db.query(ApiKey, Merchant.email).join(Merchant, Merchant.id == ApiKey.merchant_id)
            .filter(ApiKey.is_active.is_(True), ApiKey.key_kind == "customer",
                    or_(ApiKey.last_used_at < cutoff,
                        (ApiKey.last_used_at.is_(None)) & (ApiKey.created_at < cutoff)))
            .order_by(ApiKey.last_used_at.is_(None).desc(), ApiKey.last_used_at).limit(200).all())
    ctx.out(ctx.p.bold(f"active customer keys unused for {n}+ days: {len(rows)}"))
    for k, email in rows:
        used = ago(k.last_used_at, ctx.now) if k.last_used_at else "never used"
        ctx.out(f"  {_cut(email, 30):30} {short(k.id):8} {k.environment:5} {_cut(k.name, 24):24} {used}")


# ---- writes ---------------------------------------------------------------------
@command("retry", "retry <shipment> [--unhold]", "send a failed or waiting shipment to the carrier again",
         group=GROUP, args=(1, 2), writes=True,
         details="ordi retry 3fa9c1\nordi retry 3fa9c1 --unhold -r \"stock fixed\"")
def retry(ctx, ref: str, flag: str | None = None, reason: str | None = None) -> None:
    if flag not in (None, "--unhold"):
        raise Abort("the second argument can only be --unhold")
    s = find_by_prefix(ctx.db, Shipment, ref, "shipment")
    if s.status not in ("dispatch_failed", "pending_dispatch"):
        raise Abort(f"shipment is {s.status}; only dispatch_failed or pending_dispatch can be retried")
    m = ctx.db.get(Merchant, s.merchant_id)
    unhold = flag == "--unhold"
    if s.status == "dispatch_failed":
        clash = (ctx.db.query(Shipment.id).filter(Shipment.order_id == s.order_id, Shipment.id != s.id,
                 Shipment.status.notin_(("cancelled", "returned", "delivered", "dispatch_failed"))).first())
        if clash:
            raise Abort("another active shipment exists for this order; retry would duplicate it")
    lines = [f"{m.email}: retry shipment {short(s.id)} ({s.status}, {s.attempts or 0} attempts)",
             f"  last error: {_cut(s.last_error, 100)}",
             "  -> pending_dispatch, attempts 0, next attempt now, error cleared"]
    if s.hold_reason:
        if s.hold_reason in DECISION_HOLDS:
            raise Abort(f"shipment is held for '{s.hold_reason}': that is the merchant's decision (review, "
                        "confirmation or rejection) - it must be released from their dashboard, not from here")
        if not unhold:
            raise Abort(f"shipment is held for '{s.hold_reason}' - fix the cause, then use --unhold to release it")
        lines.append(f"  hold '{s.hold_reason}' will be removed")
    elif unhold:
        raise Abort("this shipment is not held; drop --unhold")
    reason = ctx.confirm(lines, reason)
    s.status = "pending_dispatch"
    s.attempts = 0
    s.next_attempt_at = ctx.now
    s.last_error = None
    if unhold:
        s.hold_reason = None
    ctx.audit("shipment_retry", m, reason, shipment=short(s.id), unhold=unhold)
    ctx.db.commit()
    ctx.done("shipment queued for dispatch")


@command("backlog-retry", "backlog-retry <m|all>", "retry waiting store orders now", group=GROUP, args=(1, 1),
         writes=True, details="ordi backlog-retry f054\nordi backlog-retry all")
def backlog_retry(ctx, ref: str, reason: str | None = None) -> None:
    q = ctx.db.query(StoreOrderBacklog).filter(StoreOrderBacklog.resolved_at.is_(None))
    m = None
    if ref.lower() != "all":
        m = find_merchant(ctx.db, ref)
        q = q.filter(StoreOrderBacklog.merchant_id == m.id)
    rows = q.all()
    if not rows:
        raise Abort("no unresolved backlog rows")
    who = m.email if m else "ALL merchants"
    reason = ctx.confirm([f"{who}: retry {len(rows)} backlog order(s) now (next attempt = now)"], reason)
    for b in rows:
        b.next_attempt_at = ctx.now
    ctx.audit("backlog_retry", m, reason, resource_id=None if m else "all", count=len(rows))
    ctx.db.commit()
    ctx.done(f"{len(rows)} backlog order(s) due now")


@command("paycheck", "paycheck <payment>", "ask Chargily about a pending payment", group=GROUP, args=(1, 1),
         writes=True, details="ordi paycheck 7be1d2")
def paycheck(ctx, ref: str, reason: str | None = None) -> None:
    pay = find_by_prefix(ctx.db, BillingPayment, ref, "payment")
    if pay.status != "pending":
        ctx.out(f"payment {short(pay.id)} is {pay.status}; nothing to check")
        return
    m = ctx.db.get(Merchant, pay.merchant_id)
    from app.core.config import settings
    if not settings.billing_enabled:
        raise Abort("billing is disabled (BILLING_ENABLED=false): nothing can be checked")
    reason = ctx.confirm([f"{m.email}: check payment {short(pay.id)} ({pay.kind} {pay.product_code}, "
                          f"{pay.amount_dzd} DZD, pending) with Chargily and fulfil it if paid"], reason)
    # The audit row is committed first: refresh_payment commits the fulfilment itself.
    ctx.audit("paycheck", m, reason, payment=short(pay.id), before="pending")
    ctx.db.commit()
    updated = refresh_payment(ctx.db, m, pay.id, client=_chargily_client)
    after = updated.status if updated is not None else pay.status
    ctx.done(f"payment is now {after}")


ANNOUNCE_DETAILS = """ordi announce "Maintenance" "Short pause tonight at 02:00"
ordi announce "Carrier issue" "Yalidine is slow today" warning
ordi announce "Hello" "Your account is ready" --to f054
ordi announce "Update" "New feature" --to f054,d6e6,someone@mail.com
ordi announce "Pro tips" "..." --plan pro          (free, starter, pro or business)
ordi announce "Renew" "Your plan ends soon" --expiring 7
ordi announce "We miss you" "..." --inactive 14
only one of --to / --plan / --expiring / --inactive; without one: every active merchant"""

TARGET_FLAGS = ("--to", "--plan", "--expiring", "--inactive")


def _announce_targets(ctx, flag: str | None, value: str | None) -> tuple[list[Merchant], str]:
    """(recipients, description). Only active merchants ever receive an announcement."""
    active = ctx.db.query(Merchant).filter(Merchant.status == MerchantStatus.ACTIVE)
    if flag is None:
        return active.all(), "all"
    if flag == "--to":
        refs = [r.strip() for r in value.split(",") if r.strip()]
        if not refs:
            raise Abort("--to needs merchant ids or emails, separated by commas")
        if len(refs) > 50:
            raise Abort("--to takes at most 50 merchants")
        found: dict = {}
        for ref in refs:
            m = find_merchant(ctx.db, ref)
            if m.status != MerchantStatus.ACTIVE:
                raise Abort(f"{m.email} is {m.status.value}, not active - remove it from --to")
            found[m.id] = m
        return list(found.values()), "to:" + ",".join(short(m.id) for m in found.values())
    if flag == "--plan":
        code = value.lower()
        if code != billing_plans.FREE_PLAN_CODE and code not in billing_plans.PAID_PLANS:
            raise Abort("--plan must be free, starter, pro or business")
        rows = [m for m in active.all()
                if (billing_plans.FREE_PLAN_CODE if not usage_service.plan_is_active(m, ctx.now) else m.plan_code)
                == code]
        return rows, f"plan:{code}"
    if flag == "--expiring":
        days = parse_int(value, 7, 1, 90, "days")
        rows = active.filter(Merchant.plan_code != billing_plans.FREE_PLAN_CODE,
                             Merchant.plan_expires_at > ctx.now,
                             Merchant.plan_expires_at <= ctx.now + timedelta(days=days)).all()
        return rows, f"expiring:{days}d"
    days = parse_int(value, 14, 1, 365, "days")  # --inactive
    recent = {mid for (mid,) in ctx.db.query(Order.merchant_id).filter(
        Order.environment == "live", Order.created_at >= ctx.now - timedelta(days=days)).distinct()}
    return [m for m in active.all() if m.id not in recent], f"inactive:{days}d"


@command("announce", "announce <title> <message> [who]",
         "notify merchants: all, or --to / --plan / --expiring / --inactive", group=GROUP,
         args=(2, 7), writes=True, details=ANNOUNCE_DETAILS)
def announce(ctx, title: str, message: str, *rest: str, reason: str | None = None) -> None:
    rest = list(rest)
    flag = value = None
    for f in TARGET_FLAGS:
        if f in rest:
            if flag is not None:
                raise Abort("use only one of --to, --plan, --expiring, --inactive")
            i = rest.index(f)
            if i + 1 >= len(rest):
                raise Abort(f"{f} needs a value - see: ordi help announce")
            flag, value = f, rest[i + 1]
            del rest[i:i + 2]
    level = rest.pop(0) if rest else None
    if rest:
        raise Abort(f"unexpected argument {rest[0]} - see: ordi help announce")
    title, message = title.strip(), message.strip()
    if not title or not message:
        raise Abort("title and message cannot be empty")
    if len(title) > 120:
        raise Abort("title is longer than 120 characters")
    if len(message) > 1000:
        raise Abort("message is longer than 1000 characters")
    if level not in (None, "warning"):
        raise Abort('the optional argument after the message can only be "warning"')
    severity = level or "info"
    merchants, target = _announce_targets(ctx, flag, value)
    if not merchants:
        raise Abort("no active merchant matches - nothing sent")
    who = "every active merchant" if target == "all" else target
    lines = [f"announce to {len(merchants)} merchant(s) ({who}), severity {severity}",
             f"  title:   {title}", f"  message: {message}", "  recipients:"]
    lines += [f"    {m.email}" for m in merchants[:8]]
    if len(merchants) > 8:
        lines.append(f"    ... and {len(merchants) - 8} more")
    reason = ctx.confirm(lines, reason)
    batch = uuid4().hex
    for m in merchants:
        notify(ctx.db, merchant_id=m.id, environment="live", kind="admin.announcement", severity=severity,
               title=title, message=message, resource_type="announcement", resource_id=batch, dedupe=False)
    ctx.audit("announce", None, reason, resource_id=target[:255], title=title, recipients=len(merchants))
    ctx.db.commit()
    ctx.done(f"announcement sent to {len(merchants)} merchant(s)")


@command("replay", "replay <m> [hours]", "retry a merchant's failed webhook deliveries", group=GROUP,
         args=(1, 2), writes=True, details="ordi replay f054\nordi replay f054 72")
def replay(ctx, ref: str, hours: str | None = None, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    h = parse_int(hours, 24, 1, 168, "hours")
    rows = (ctx.db.query(WebhookDelivery).join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
            .filter(WebhookEndpoint.merchant_id == m.id, WebhookDelivery.status == "failed",
                    WebhookDelivery.created_at >= ctx.now - timedelta(hours=h)).all())
    if not rows:
        raise Abort(f"no failed deliveries in the last {h} h")
    reason = ctx.confirm([f"{m.email}: replay {len(rows)} failed webhook delivery(ies) from the last {h} h "
                          "(status pending, attempts 0, send now)"], reason)
    for d in rows:
        d.status = "pending"
        d.attempts = 0  # the dispatcher gives up again after one try if attempts stay at the maximum
        d.next_attempt_at = ctx.now
        d.processing_started_at = None
        d.last_error = None
    ctx.audit("webhook_replay", m, reason, count=len(rows))
    ctx.db.commit()
    ctx.done(f"{len(rows)} delivery(ies) queued")
