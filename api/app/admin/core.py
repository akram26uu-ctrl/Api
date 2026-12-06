"""Shared pieces of the ordi admin CLI: helpers, the command context and the registry.

A command module registers functions with ``@command(...)``; each function takes a
``Ctx`` first. Writes take ``reason=None`` as a keyword and must call
``ctx.confirm`` (shows the change, asks a reason and a typed "yes") and then
``ctx.audit`` before committing.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import String, cast, func
from sqlalchemy.orm import Session

from app.models.api_key import ApiKey
from app.models.merchant import Merchant
from app.services.audit_service import AuditService

UTC = timezone.utc

GROUP_ORDER = ["Overview", "Merchants", "Change", "Growth", "Risk", "Operations", "Support", "Users", "Server"]


class Abort(Exception):
    """A clean refusal: printed as is, the transaction is rolled back, exit code 1."""


class Paint:
    """ANSI colours when writing to a terminal, plain text otherwise."""

    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _c(self, code: str, text) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else str(text)

    def bold(self, t): return self._c("1", t)
    def dim(self, t): return self._c("2", t)
    def green(self, t): return self._c("32", t)
    def yellow(self, t): return self._c("33", t)
    def red(self, t): return self._c("31", t)
    def cyan(self, t): return self._c("36", t)

    GOOD = ("active", "paid", "delivered", "allow", "confirmed", "ok", "done", "sent", "read", "on")
    BAD = ("suspended", "failed", "revoked", "block", "reject", "cancelled", "returned", "dispatch_failed",
           "disabled", "error", "off")
    WAIT = ("pending", "review", "pending_verification", "pending_dispatch", "queued", "processing", "candidate")

    def status(self, value: str, width: int = 0, label: str | None = None) -> str:
        """Colour by meaning; pads ``label`` (default: value) to ``width`` before colouring."""
        label = value if label is None else label
        text = f"{label:{width}}" if width else label
        if value in self.GOOD:
            return self.green(text)
        if value in self.BAD:
            return self.red(text)
        if value in self.WAIT:
            return self.yellow(text)
        return text


# ---- small helpers --------------------------------------------------------------

def short(value) -> str:
    return str(value).replace("-", "")[:8] if value else "-"


def aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def date(value: datetime | None) -> str:
    return aware(value).strftime("%Y-%m-%d") if value else "-"


def stamp(value: datetime | None) -> str:
    return aware(value).strftime("%Y-%m-%d %H:%M") if value else "-"


def ago(value: datetime | None, now: datetime) -> str:
    if value is None:
        return "never"
    seconds = int((now - aware(value)).total_seconds())
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    if seconds < 129600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"


def money(value) -> str:
    return f"{int(value or 0):,} DZD"


def count(q) -> int:
    return int(q.scalar() or 0)


def mask_phone(phone: str | None) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 6:
        return "•" * len(digits)
    return f"{digits[:4]} •• •• {digits[-2:]}"


_PHONE_RUN = re.compile(r"(?<!\d)(?:\+?213|0)\d{8,9}(?!\d)")


def scrub_phones(text: str) -> str:
    """Mask phone numbers inside free text (carrier / WhatsApp error messages)."""
    return _PHONE_RUN.sub(lambda m: mask_phone(m.group(0)), text or "")


def parse_int(value: str | None, default: int, low: int, high: int, name: str) -> int:
    """Optional whole-number argument with bounds; Abort with a clear message otherwise."""
    if value is None:
        return default
    try:
        number = int(value)
    except ValueError:
        raise Abort(f"{name} must be a whole number")
    if not low <= number <= high:
        raise Abort(f"{name} must be between {low} and {high}")
    return number


def hex_prefix(ref: str, what: str) -> str:
    key = ref.strip().replace("-", "").lower()
    if len(key) < 4 or any(c not in "0123456789abcdef" for c in key):
        raise Abort(f"give at least 4 characters of the {what} id")
    return key


def find_by_prefix(db: Session, model, ref: str, what: str, *filters):
    """One row of ``model`` whose UUID id starts with ``ref`` (dashes ignored)."""
    key = hex_prefix(ref, what)
    ids = func.replace(cast(model.id, String), "-", "")
    rows = db.query(model).filter(ids.like(f"{key}%"), *filters).limit(5).all()
    if not rows:
        raise Abort(f"no {what} id starts with {ref}")
    if len(rows) > 1:
        raise Abort(f"{ref} matches several {what}s - type more characters")
    return rows[0]


def find_merchant(db: Session, ref: str) -> Merchant:
    ref = ref.strip()
    if "@" in ref:
        merchant = db.query(Merchant).filter(func.lower(Merchant.email) == ref.lower()).first()
        if merchant is None:
            raise Abort(f"no merchant with email {ref}")
        return merchant
    key = ref.replace("-", "").lower()
    if len(key) < 4 or any(c not in "0123456789abcdef" for c in key):
        raise Abort("give at least 4 characters of the merchant id, or the email")
    ids = func.replace(cast(Merchant.id, String), "-", "")
    rows = db.query(Merchant).filter(ids.like(f"{key}%")).limit(5).all()
    if not rows:
        raise Abort(f"no merchant id starts with {ref}")
    if len(rows) > 1:
        names = ", ".join(f"{short(m.id)} {m.email}" for m in rows)
        raise Abort(f"{ref} matches several merchants: {names} - type more characters")
    return rows[0]


def find_key(db: Session, merchant: Merchant, ref: str) -> ApiKey:
    return find_by_prefix(db, ApiKey, ref, "key", ApiKey.merchant_id == merchant.id)


# ---- context ------------------------------------------------------------------

class Ctx:
    def __init__(self, db: Session, out: Callable[[str], None] = print, ask: Callable[[str], str] = input,
                 actor: str = "unknown", color: bool = False, now: datetime | None = None):
        self.db, self.out, self.ask, self.actor = db, out, ask, actor
        self.p = Paint(color)
        self.now = now or datetime.now(UTC)

    def confirm(self, lines: list[str], reason: str | None) -> str:
        for line in lines:
            self.out(line)
        while not reason:
            reason = self.ask("reason: ").strip()
        if self.ask("type yes to apply: ").strip().lower() != "yes":
            raise Abort("cancelled, nothing changed")
        return reason

    def audit(self, action: str, merchant: Merchant | None, reason: str, *, resource_id: str | None = None,
              **meta) -> None:
        """audit_logs row ``admin.<action>``; merchant_id stays NULL so merchants never see operator notes."""
        if merchant is not None:
            meta.setdefault("email", merchant.email)
        AuditService(self.db).record(
            action=f"admin.{action}", resource_type="merchant" if merchant is not None else "system",
            resource_id=resource_id or (str(merchant.id) if merchant is not None else None),
            environment="live", ip_address=os.environ.get("ORDI_IP") or None,
            metadata={"by": self.actor, "reason": reason, **meta},
        )

    def done(self, text: str) -> None:
        self.out(self.p.green(f"done: {text}"))


# ---- registry -----------------------------------------------------------------

@dataclass
class Spec:
    name: str
    usage: str
    summary: str
    group: str
    details: str = ""
    min_args: int = 0
    max_args: int = 0
    writes: bool = False
    func: Callable | None = field(default=None, repr=False)
    remote: bool = False  # runs elsewhere (Control Plane container or the host wrapper): help only
    hidden: bool = False


REGISTRY: dict[str, Spec] = {}


def command(name: str, usage: str, summary: str, *, group: str, details: str = "",
            args: tuple[int, int] = (0, 0), writes: bool = False, hidden: bool = False):
    if group not in GROUP_ORDER:
        raise ValueError(f"unknown group {group}")

    def wrap(func):
        if name in REGISTRY:
            raise ValueError(f"duplicate ordi command {name}")
        REGISTRY[name] = Spec(name, usage, summary, group, details, args[0], args[1], writes, func, hidden=hidden)
        return func
    return wrap


def remote(name: str, usage: str, summary: str, *, group: str, details: str = "") -> None:
    if name in REGISTRY:
        raise ValueError(f"duplicate ordi command {name}")
    REGISTRY[name] = Spec(name, usage, summary, group, details, remote=True)


# Underscore aliases kept for code moved from the single-file CLI.
_short, _aware, _date, _stamp, _ago, _money, _count = short, aware, date, stamp, ago, money, count
