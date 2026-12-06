"""ordi support commands: operator notes, merchant timeline and settings changes."""
from __future__ import annotations

import re
from datetime import datetime

from app.admin.core import Abort, _aware, _date, _money, _stamp, command, find_merchant
from app.core.business_context import normalize_category
from app.models.admin_note import AdminNote
from app.models.audit_log import AuditLog
from app.models.billing import BillingPayment
from app.models.order import Order

NOTE_MAX = 1000


def notes_for(db, merchant_id, n: int) -> list[tuple[datetime, str, str]]:
    """Newest first: (created_at, by, body)."""
    rows = (db.query(AdminNote).filter(AdminNote.merchant_id == merchant_id)
            .order_by(AdminNote.created_at.desc(), AdminNote.id).limit(n).all())
    return [(r.created_at, r.by, r.body) for r in rows]


@command('note', 'note <m> [text]', 'list the notes of a merchant, or add one', group='Support', args=(1, 2),
         details='ordi note f054\nordi note f054 "called, wants Pro" -r call', writes=True)
def note(ctx, ref: str, text: str | None = None, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    if text is None:
        rows = notes_for(ctx.db, m.id, 10_000)
        if not rows:
            ctx.out("no notes")
            return
        for created_at, by, body in rows:
            ctx.out(f"{_stamp(created_at)}  {by:10} {body}")
        return
    text = text.strip()
    if not text:
        raise Abort("note text is empty")
    if len(text) > NOTE_MAX:
        raise Abort(f"note is too long ({len(text)} characters, max {NOTE_MAX})")
    reason = ctx.confirm([f"{m.email}: add note", f"  {text}"], reason)
    ctx.db.add(AdminNote(merchant_id=m.id, body=text, by=ctx.actor))
    ctx.audit("note", m, reason, note=text[:200])
    ctx.db.commit()
    ctx.done(f"note added to {m.email}")


@command('timeline', 'timeline <m>', 'one chronological list of what happened to a merchant', group='Support',
         args=(1, 1), details='ordi timeline f054')
def timeline(ctx, ref: str) -> None:
    db = ctx.db
    m = find_merchant(db, ref)
    events: list[tuple[datetime, str, str]] = []

    def add(ts, kind: str, text: str) -> None:
        if ts is not None:
            events.append((_aware(ts), kind, text))

    add(m.created_at, "created", m.email)
    for env in ("test", "live"):
        first = (db.query(Order).filter(Order.merchant_id == m.id, Order.environment == env)
                 .order_by(Order.created_at).first())
        if first is not None:
            add(first.created_at, "order", f"first {env} order")
    for pay in db.query(BillingPayment).filter(BillingPayment.merchant_id == m.id).all():
        label = f"{pay.product_code}{'' if pay.livemode else ' (test)'}"
        add(pay.created_at, "payment", f"started {label} {_money(pay.amount_dzd)} ({pay.status})")
        if pay.paid_at is not None and pay.status == "paid":
            add(pay.paid_at, "payment", f"paid {pay.product_code} {pay.amount_dzd:,} DZD")
    logs = (db.query(AuditLog).filter(AuditLog.action.like("admin.%"), AuditLog.resource_id == str(m.id))
            .all())
    for log in logs:
        meta = log.metadata_json or {}
        action = log.action[len("admin."):]
        if action == "note":
            continue  # shown from the notes table
        add(log.created_at, "admin", f"{action} by {meta.get('by', '?')}: {meta.get('reason', '-')}")
    for created_at, by, body in notes_for(db, m.id, 10_000):
        add(created_at, "note", f"{by}: {body}")
    if m.plan_started_at is not None:
        add(m.plan_started_at, "plan", f"plan {m.plan_code} started")
    if m.plan_expires_at is not None:
        upcoming = _aware(m.plan_expires_at) > ctx.now
        add(m.plan_expires_at, "plan", f"plan {m.plan_code} ends" + (" (upcoming)" if upcoming else ""))

    events.sort(key=lambda e: e[0])
    shown = events[-60:]
    if len(events) > len(shown):
        ctx.out(ctx.p.dim(f"... {len(events) - len(shown)} older events not shown"))
    for ts, kind, text in shown:
        ctx.out(f"{_stamp(ts)}  {kind:10} {text}")


# ---- set ----------------------------------------------------------------------

def _onoff(value: str) -> bool:
    v = value.strip().lower()
    if v not in ("on", "off"):
        raise Abort("value must be on or off")
    return v == "on"


def _number(low: int, high: int, name: str):
    def parse(value: str) -> int:
        try:
            n = int(value)
        except ValueError:
            raise Abort(f"{name} must be a whole number")
        if not low <= n <= high:
            raise Abort(f"{name} must be between {low} and {high}")
        return n
    return parse


def _clock(value: str) -> str:
    if not re.fullmatch(r"\d{2}:\d{2}", value.strip()):
        raise Abort("time must look like HH:MM (00:00 to 23:59)")
    hh, mm = (int(x) for x in value.strip().split(":"))
    if hh > 23 or mm > 59:
        raise Abort("time must look like HH:MM (00:00 to 23:59)")
    return f"{hh:02d}:{mm:02d}"


def _category(value: str) -> str:
    if not value.strip():
        raise Abort("category is empty")
    return normalize_category(value)


def _fmt_bool(v: bool) -> str:
    return "on" if v else "off"


# key -> (Merchant field, parser, formatter)
SETTINGS = {
    "shadow": ("is_shadow_mode_enabled", _onoff, _fmt_bool),
    "whatsapp": ("whatsapp_confirmation_enabled", _onoff, _fmt_bool),
    "whatsapp-auto": ("whatsapp_auto_update_status", _onoff, _fmt_bool),
    "attempts": ("confirmation_max_attempts", _number(1, 10, "attempts"), str),
    "retry-minutes": ("confirmation_retry_minutes", _number(15, 1440, "retry-minutes"), str),
    "call-start": ("confirmation_call_start", _clock, str),
    "call-end": ("confirmation_call_end", _clock, str),
    "category": ("primary_business_category", _category, str),
}


@command('set', 'set <m> <key> <value>', 'change one merchant setting', group='Support', args=(3, 3),
         details='keys: ' + ', '.join(SETTINGS) + '\n'
                 'shadow|whatsapp|whatsapp-auto on|off; attempts 1-10; retry-minutes 15-1440;\n'
                 'call-start|call-end HH:MM (start before end); category <text>\n'
                 'ordi set f054 shadow off', writes=True)
def set_setting(ctx, ref: str, key: str, value: str, reason: str | None = None) -> None:
    m = find_merchant(ctx.db, ref)
    key = key.lower()
    if key not in SETTINGS:
        raise Abort(f"unknown key {key} - valid keys: {', '.join(SETTINGS)}")
    field, parse, fmt = SETTINGS[key]
    new = parse(value)
    old = getattr(m, field)
    if old == new:
        raise Abort(f"{key} is already {fmt(new)}")
    if key in ("call-start", "call-end"):
        start = new if key == "call-start" else m.confirmation_call_start
        end = new if key == "call-end" else m.confirmation_call_end
        if not start < end:
            raise Abort(f"call-start ({start}) must be before call-end ({end})")
    reason = ctx.confirm([f"{m.email}: {key} {fmt(old)} -> {fmt(new)}"], reason)
    setattr(m, field, new)
    ctx.audit("setting", m, reason, key=key, before=fmt(old), after=fmt(new))
    ctx.db.commit()
    ctx.done(f"{m.email}: {key} is now {fmt(new)}")
