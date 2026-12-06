"""ordi risk commands: phone lookup, block/trust lists, risk overview and the learned model."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta, timezone

from sqlalchemy import func

from app.admin.core import (
    Abort, command, find_by_prefix, find_merchant, mask_phone, parse_int, short, stamp,
)
from app.core.dz_input import normalize_dz_phone
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.phone_identifier import PhoneIdentifier
from app.models.phone_list_entry import PhoneListEntry
from app.models.risk_assessment import RiskAssessment
from app.models.risk_model import AIReview, RiskModelVersion
from app.services.ml.training import ActivationRefused, activate

UTC = timezone.utc
BAD_STATUSES = (OrderStatus.RETURNED, OrderStatus.CANCELLED)
BAD_OUTCOMES = ("returned", "cancelled")


def _phone(value: str) -> str:
    """The app's own local form (same rules as the merchant phone lists)."""
    if any(ch.isalpha() for ch in value):
        raise Abort("phone number must contain only digits")
    phone = normalize_dz_phone(value)
    if len(phone) != 10 or not phone.startswith("0") or phone.startswith("00"):
        raise Abort(f"invalid Algerian phone number: {value}")
    return phone


def _latest_decisions(db, order_ids) -> dict:
    out = {}
    ids = list(order_ids)
    for i in range(0, len(ids), 500):
        for a in (db.query(RiskAssessment).filter(RiskAssessment.order_id.in_(ids[i:i + 500]))
                  .order_by(RiskAssessment.created_at.asc()).all()):
            out[a.order_id] = a.decision.value
    return out


def _pct(n: int, total: int) -> str:
    return f"{100 * n / total:.0f}%" if total else "-"


# ---- phone -------------------------------------------------------------------
@command("phone", "phone <number>", "everything known about one phone across all merchants", group="Risk",
         args=(1, 1), details="ordi phone 0555123456\nOrders of every merchant, decisions, returns and the lists it is on.")
def phone(ctx, number: str) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    local = _phone(number)
    o(p.bold(f"Phone {local}") + p.dim(f"   ({mask_phone(local)})"))
    ident = db.query(PhoneIdentifier).filter(PhoneIdentifier.phone == local).first()
    entries = db.query(PhoneListEntry, Merchant.email).join(
        Merchant, Merchant.id == PhoneListEntry.merchant_id).filter(PhoneListEntry.phone == local).all()
    orders = (db.query(Order).filter(Order.phone_identifier_id == ident.id).all()) if ident else []
    if not orders and not entries:
        o("not seen: no orders and on no list")
        return
    decisions = _latest_decisions(db, [x.id for x in orders])
    outcomes = dict(db.query(OrderOutcome.order_id, OrderOutcome.outcome_status).filter(
        OrderOutcome.order_id.in_([x.id for x in orders])).all()) if orders else {}
    live = [x for x in orders if x.environment == "live"]
    test = [x for x in orders if x.environment != "live"]
    o(f"orders {len(orders)} total   live {len(live)}   test {len(test)}   merchants "
      f"{len({x.merchant_id for x in orders})}")
    if orders:
        o(f"first seen {stamp(min(x.created_at for x in orders))}   last seen {stamp(max(x.created_at for x in orders))}")
        for label, group in (("live", live), ("test", test)):
            if not group:
                continue
            by_status = Counter(x.status.value for x in group)
            by_dec = Counter(decisions.get(x.id, "none") for x in group)
            bad = sum(1 for x in group if x.status in BAD_STATUSES or outcomes.get(x.id) in BAD_OUTCOMES)
            o(p.bold(f"{label}"))
            o("  status   " + "  ".join(f"{k} {v}" for k, v in sorted(by_status.items())))
            o("  decision " + "  ".join(f"{k} {v}" for k, v in sorted(by_dec.items())))
            o(f"  returned/cancelled {bad} ({_pct(bad, len(group))})")
        if outcomes:
            o("  outcomes " + "  ".join(f"{k} {v}" for k, v in sorted(Counter(outcomes.values()).items())))
    per = defaultdict(list)
    for x in orders:
        per[x.merchant_id].append(x)
    ids = set(per) | {e.merchant_id for e, _ in entries}
    emails = dict(db.query(Merchant.id, Merchant.email).filter(Merchant.id.in_(ids)).all()) if ids else {}
    lists = {e.merchant_id: e.list_type for e, _ in entries}
    o(p.bold(f"{'merchant':34}  {'orders':>6}  {'last order':16}  list"))
    for mid in sorted(ids, key=lambda k: -len(per.get(k, []))):
        rows = per.get(mid, [])
        last = stamp(max(x.created_at for x in rows)) if rows else "-"
        kind = lists.get(mid)
        o(f"{emails.get(mid, short(mid))[:34]:34}  {len(rows):>6}  {last:16}  "
          f"{p.status(kind or '-')}")


# ---- blocklist ---------------------------------------------------------------
@command("blocklist", "blocklist [m] [add|remove <phone>]", "phone block/trust lists", group="Risk",
         args=(0, 4), writes=True,
         details=("ordi blocklist                       phones blocked by merchants (top 50)\n"
                  "ordi blocklist f054                  that merchant's block and trust lists\n"
                  "ordi blocklist f054 add 0555123456 \"fake orders\"\n"
                  "ordi blocklist f054 remove 0555123456"))
def blocklist(ctx, ref: str | None = None, action: str | None = None, number: str | None = None,
              note: str | None = None, reason: str | None = None) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    if ref is None:
        rows = (db.query(PhoneListEntry.phone, func.count(func.distinct(PhoneListEntry.merchant_id)),
                         func.min(PhoneListEntry.created_at), func.min(PhoneListEntry.note))
                .filter(PhoneListEntry.list_type == "block").group_by(PhoneListEntry.phone)
                .order_by(func.count(func.distinct(PhoneListEntry.merchant_id)).desc(), PhoneListEntry.phone)
                .limit(50).all())
        if not rows:
            o("no blocked phones")
            return
        o(p.bold(f"{'phone':16}  {'merchants':>9}  {'first added':16}  note"))
        for ph, n, first, sample in rows:
            o(f"{mask_phone(ph):16}  {n:>9}  {stamp(first):16}  {p.dim((sample or '')[:50])}")
        return
    m = find_merchant(db, ref)
    if action is None:
        rows = (db.query(PhoneListEntry).filter(PhoneListEntry.merchant_id == m.id)
                .order_by(PhoneListEntry.list_type, PhoneListEntry.created_at.desc()).all())
        if not rows:
            o(f"{m.email}: both lists are empty")
            return
        o(p.bold(f"{m.email}"))
        o(p.bold(f"{'phone':16}  {'list':6}  {'added':16}  note"))
        for e in rows:
            o(f"{mask_phone(e.phone):16}  {p.status(e.list_type, 6)}"
              f"  {stamp(e.created_at):16}  {p.dim(e.note or '')}")
        return
    if action not in ("add", "remove") or number is None:
        raise Abort("usage: blocklist <m> add <phone> [note]  |  blocklist <m> remove <phone>")
    local = _phone(number)
    existing = db.query(PhoneListEntry).filter(
        PhoneListEntry.merchant_id == m.id, PhoneListEntry.phone == local).first()
    if action == "add":
        note = (note or "").strip() or None
        if note and len(note) > 200:
            raise Abort("note is at most 200 characters")
        if existing is not None and existing.list_type == "block":
            raise Abort(f"{mask_phone(local)} is already blocked by {m.email}")
        lines = [f"{m.email}: block {mask_phone(local)}" + (f'  note "{note}"' if note else "")]
        if existing is not None:
            lines.append("  moves from the trust list to the block list")
        reason = ctx.confirm(lines, reason)
        if existing is not None:
            existing.list_type, existing.note = "block", note
        else:
            db.add(PhoneListEntry(merchant_id=m.id, phone=local, list_type="block", note=note))
        ctx.audit("blocklist_add", m, reason, phone=mask_phone(local),
                  moved_from_trust=existing is not None)
        db.commit()
        ctx.done(f"{mask_phone(local)} blocked for {m.email}")
        return
    if existing is None or existing.list_type != "block":
        raise Abort(f"{mask_phone(local)} is not in the block list of {m.email}")
    reason = ctx.confirm([f"{m.email}: remove {mask_phone(local)} from the block list"], reason)
    db.delete(existing)
    ctx.audit("blocklist_remove", m, reason, phone=mask_phone(local))
    db.commit()
    ctx.done(f"{mask_phone(local)} unblocked for {m.email}")


# ---- risk --------------------------------------------------------------------
@command("risk", "risk [days]", "decision mix, return rate by decision, shadow mode, AI reviews", group="Risk",
         args=(0, 1), details="ordi risk\nordi risk 7")
def risk(ctx, days: str | None = None) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    n = parse_int(days, 30, 1, 365, "days")
    since = ctx.now - timedelta(days=n)
    rows = (db.query(Order.id, Order.environment, Order.status, OrderOutcome.outcome_status)
            .outerjoin(OrderOutcome, OrderOutcome.order_id == Order.id)
            .filter(Order.created_at >= since).all())
    o(p.bold(f"Risk, last {n} days"))
    env = Counter(r[1] for r in rows)
    o(f"orders {len(rows)}   live {env.get('live', 0)}   test {env.get('test', 0)}")
    decisions = _latest_decisions(db, [r[0] for r in rows])
    mix = Counter(decisions.get(r[0], "none") for r in rows)
    o(p.bold("Latest decision (all orders)"))
    o("  " + "   ".join(f"{p.status(k, 0, k)} {mix.get(k, 0)} ({_pct(mix.get(k, 0), len(rows))})"
                         for k in ("allow", "review", "reject", "none") if k != "none" or mix.get(k)))
    o(p.bold("Returned or cancelled, live orders"))
    live = [r for r in rows if r[1] == "live"]
    for k in ("allow", "review", "reject"):
        group = [r for r in live if decisions.get(r[0]) == k]
        bad = sum(1 for r in group if r[2] in BAD_STATUSES or r[3] in BAD_OUTCOMES)
        o(f"  {p.status(k, 7)} {len(group):>6} orders   {bad:>5} bad   {_pct(bad, len(group))}")
    shadow = [e for (e,) in db.query(Merchant.email).filter(
        Merchant.status == MerchantStatus.ACTIVE, Merchant.is_shadow_mode_enabled.is_(True))
        .order_by(Merchant.email).all()]
    o(p.bold(f"Shadow mode merchants ({len(shadow)})"))
    for e in shadow[:50]:
        o(f"  {e}")
    if len(shadow) > 50:
        o(p.dim(f"  ... and {len(shadow) - 50} more"))
    reviews = dict(db.query(AIReview.status, func.count(AIReview.id)).filter(
        AIReview.created_at >= since).group_by(AIReview.status).all())
    avg = db.query(func.avg(AIReview.latency_ms)).filter(
        AIReview.created_at >= since, AIReview.latency_ms.isnot(None)).scalar()
    o(p.bold("AI reviews"))
    o("  " + ("   ".join(f"{k} {v}" for k, v in sorted(reviews.items())) or "none")
      + (f"   average latency {int(avg)} ms" if avg is not None else ""))


# ---- model -------------------------------------------------------------------
def _metrics(report: dict) -> str:
    keys = [k for k in ("auc", "precision", "recall") if isinstance(report.get(k), (int, float))]
    return "  ".join(f"{k} {report[k]:.3f}" for k in keys[:2])


@command("model", "model [activate <version> [--force]]", "learned risk model versions; activate one", group="Risk",
         args=(0, 3), writes=True,
         details="ordi model\nordi model activate 3fa9\nordi model activate 3fa9 --force   below the required level")
def model(ctx, *args: str, reason: str | None = None) -> None:
    db, p, o = ctx.db, ctx.p, ctx.out
    if not args:
        rows = db.query(RiskModelVersion).order_by(RiskModelVersion.created_at.desc()).limit(30).all()
        if not rows:
            o("no model versions")
            return
        o(p.bold(f"{'id':8}  {'status':9}  {'trained':>8}  {'created':16}  {'activated':16}  ready  metrics"))
        for v in rows:
            rep = v.report or {}
            ready = rep.get("ready")
            line = (f"{short(v.id):8}  {v.status:9}  {v.trained_on:>8}  {stamp(v.created_at):16}  "
                    f"{stamp(v.activated_at):16}  {str(ready) if ready is not None else '-':5}  {_metrics(rep)}")
            o(p.bold(p.green(line)) if v.status == "active" else line)
        return
    if args[0] != "activate" or len(args) not in (2, 3) or (len(args) == 3 and args[2] != "--force"):
        raise Abort("usage: model  |  model activate <version> [--force]")
    force = len(args) == 3
    v = find_by_prefix(db, RiskModelVersion, args[1], "model version")
    current = db.query(RiskModelVersion).filter(RiskModelVersion.status == "active").first()
    ready = (v.report or {}).get("ready")
    lines = [f"activate model {short(v.id)}   ready {ready}   trained on {v.trained_on}"
             + ("   FORCED" if force else ""),
             f"  active {short(current.id) if current else 'none'} -> {short(v.id)}"]
    reason = ctx.confirm(lines, reason)
    try:
        activate(db, v, force=force)
    except ActivationRefused as exc:
        raise Abort(f"refused: {exc}")
    ctx.audit("model_activate", None, reason, resource_id=str(v.id), force=force)
    db.commit()
    ctx.done(f"model {short(v.id)} is active")
