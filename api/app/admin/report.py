"""Operator alerts and the on-demand report (`ordi report`, `ordi alerts`) used by ops-watch.

ops-watch (scripts/ops_watch.py) calls ``run_once`` every few minutes: it runs the
checks, keeps one OpsAlertState row per alert key, and emails OPS_ALERT_EMAIL once
when an alert starts and once when it clears. A daily report is sent only when
OPS_REPORT_HOUR is set (Algiers time).
"""
from __future__ import annotations

import logging
import os
import shutil
import smtplib
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from sqlalchemy import func, or_

from app.admin.core import Ctx, command, stamp
from app.core.config import settings
from app.models.billing import BillingPayment
from app.models.ops_alert import OpsAlertState
from app.models.risk_model import AIReview
from app.models.shipment import Shipment
from app.models.store_order_backlog import StoreOrderBacklog
from app.models.webhook_delivery import WebhookDelivery
from app.models.whatsapp_message import WhatsAppMessage

logger = logging.getLogger(__name__)
UTC = timezone.utc
ALGIERS = timezone(timedelta(hours=1))  # no daylight saving
DAILY_KEY = "_daily_report"


@dataclass(frozen=True)
class Alert:
    key: str
    severity: str  # critical | warning
    text: str


def _http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - fixed internal URLs
            return 200 <= response.status < 300
    except Exception:  # noqa: BLE001
        return False


def check(db, now: datetime, *, http: bool = True, disk_path: str = "/") -> list[Alert]:
    alerts: list[Alert] = []
    if http:
        for key, name, url in (("api_down", "API", os.environ.get("OPS_API_URL", "http://api:8000/readyz")),
                               ("cp_down", "Control Plane",
                                os.environ.get("OPS_CP_URL", "http://control-plane:8010/healthz"))):
            if not _http_ok(url):
                alerts.append(Alert(key, "critical", f"{name} health check fails ({url})"))

    stuck = now - timedelta(minutes=15)
    n = db.query(func.count(WebhookDelivery.id)).filter(
        WebhookDelivery.status == "pending",
        or_(WebhookDelivery.next_attempt_at < stuck,
            WebhookDelivery.next_attempt_at.is_(None) & (WebhookDelivery.created_at < stuck))).scalar() or 0
    if n:
        alerts.append(Alert("webhooks_stuck", "critical",
                            f"{n} merchant webhook(s) overdue by 15+ min - is the worker running?"))

    n = db.query(func.count(StoreOrderBacklog.id)).filter(
        StoreOrderBacklog.resolved_at.is_(None), StoreOrderBacklog.next_attempt_at < now - timedelta(hours=1)
    ).scalar() or 0
    if n:
        alerts.append(Alert("backlog_stuck", "warning", f"{n} store order(s) waiting 1+ h in the backlog"))

    n = db.query(func.count(AIReview.id)).filter(
        AIReview.status == "queued", AIReview.queued_at < now - timedelta(minutes=30)).scalar() or 0
    if n:
        alerts.append(Alert("ai_queue_stuck", "warning", f"{n} AI review(s) queued for 30+ min"))
    n = db.query(func.count(AIReview.id)).filter(
        AIReview.status == "failed", AIReview.updated_at >= now - timedelta(hours=1)).scalar() or 0
    if n >= 5:
        alerts.append(Alert("ai_failing", "warning", f"{n} AI reviews failed in the last hour"))

    n = db.query(func.count(Shipment.id)).filter(
        Shipment.status == "dispatch_failed", Shipment.updated_at >= now - timedelta(hours=24)).scalar() or 0
    if n:
        alerts.append(Alert("shipments_failed", "warning",
                            f"{n} shipment(s) failed to dispatch in the last 24 h - ordi shipments"))

    n = db.query(func.count(WhatsAppMessage.id)).filter(
        WhatsAppMessage.status == "failed", WhatsAppMessage.updated_at >= now - timedelta(hours=1)).scalar() or 0
    if n >= 5:
        alerts.append(Alert("whatsapp_failing", "warning", f"{n} WhatsApp messages failed in the last hour"))

    n = db.query(func.count(BillingPayment.id)).filter(
        BillingPayment.status == "failed", BillingPayment.updated_at >= now - timedelta(hours=24)).scalar() or 0
    if n:
        alerts.append(Alert("payments_failed", "warning", f"{n} payment(s) failed in the last 24 h - ordi payments"))

    try:
        usage = shutil.disk_usage(disk_path)
        pct = usage.used / usage.total * 100
        if pct >= 90:
            alerts.append(Alert("disk_full", "critical",
                                f"server disk {pct:.0f}% full ({usage.free // 2**30} GB free) - ordi cleanup"))
    except OSError:
        pass
    return alerts


# A problem must still be there this long before it becomes an alert, so a restart or a
# deploy that overlaps one check does not send an email.
GRACE = timedelta(minutes=4)


def sync_states(db, alerts: list[Alert], now: datetime) -> tuple[list[Alert], list[OpsAlertState]]:
    """Update stored alert states; returns (alerts that just started, states that just cleared).

    A new problem is first "pending" (first_seen_at set, active False) and becomes active only
    when a later check still sees it after GRACE.
    """
    from app.admin.core import aware

    rows = {row.key: row for row in db.query(OpsAlertState).all() if not row.key.startswith("_")}
    started: list[Alert] = []
    for alert in alerts:
        row = rows.get(alert.key)
        if row is None:
            row = OpsAlertState(key=alert.key, active=False)
            db.add(row)
        if not row.active:
            if row.first_seen_at is None:
                row.first_seen_at = now
            elif aware(row.first_seen_at) <= now - GRACE:
                row.active, row.last_sent_at = True, None
                started.append(alert)
        row.severity, row.detail = alert.severity, alert.text[:500]
    current = {a.key for a in alerts}
    cleared = [row for key, row in rows.items() if row.active and key not in current]
    for row in cleared:
        row.active = False
    for key, row in rows.items():
        if key not in current:
            row.first_seen_at = None
    db.flush()
    return started, cleared


def alert_recipient() -> str:
    return os.environ.get("OPS_ALERT_EMAIL", "").strip()


def send_ops_email(subject: str, body: str) -> bool:
    """Plain-text email to OPS_ALERT_EMAIL. False when not configured; raises on delivery failure."""
    recipient = alert_recipient()
    if not recipient or not all((settings.smtp_host, settings.smtp_username, settings.smtp_password,
                                 settings.email_from)):
        return False
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.email_from
    message["To"] = recipient
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.starttls()
        smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
    return True


def report_text(db, now: datetime, alerts: list[Alert] | None = None) -> str:
    from app.admin import merchants

    lines: list[str] = []
    ctx = Ctx(db, out=lines.append, color=False, now=now)
    merchants.stats(ctx)
    lines.append("")
    merchants.health(ctx)
    lines.append("")
    alerts = check(db, now) if alerts is None else alerts
    lines.append("Alerts")
    lines += [f"  [{a.severity}] {a.text}" for a in alerts] or ["  none"]
    return "\n".join(lines)


def _daily_due(db, now: datetime) -> bool:
    hour = os.environ.get("OPS_REPORT_HOUR", "").strip()
    if not hour.isdigit():
        return False
    local = now.astimezone(ALGIERS)
    if local.hour != int(hour):
        return False
    row = db.get(OpsAlertState, DAILY_KEY)
    return row is None or row.last_sent_at is None or row.last_sent_at.astimezone(ALGIERS).date() != local.date()


def run_once(db, now: datetime | None = None, *, send=send_ops_email, http: bool = True) -> dict:
    """One ops-watch cycle. State is committed before any email; an alert whose email failed
    (last_sent_at still empty) is retried on the next cycle, never re-sent once delivered."""
    now = now or datetime.now(UTC)
    alerts = check(db, now, http=http)
    started, cleared = sync_states(db, alerts, now)
    db.commit()
    result = {"active": len(alerts), "started": [a.key for a in started], "cleared": [r.key for r in cleared],
              "emailed": False, "daily": False}
    unsent = db.query(OpsAlertState).filter(OpsAlertState.active.is_(True), OpsAlertState.last_sent_at.is_(None),
                                            ~OpsAlertState.key.startswith("_", autoescape=True)).all()
    try:
        if unsent:
            body = "Problem(s):\n" + "\n".join(f"  [{r.severity}] {r.detail}" for r in unsent)
            body += "\n\nAll active now:\n" + "\n".join(f"  [{a.severity}] {a.text}" for a in alerts)
            body += "\n\nOn the server: ordi alerts / ordi health"
            critical = any(r.severity == "critical" for r in unsent)
            if send(f"[Ordium] {'CRITICAL' if critical else 'alert'}: {(unsent[0].detail or '')[:80]}", body):
                result["emailed"] = True
                for row in unsent:
                    row.last_sent_at = now
                db.commit()
        if cleared:
            body = "Resolved:\n" + "\n".join(f"  {row.detail}" for row in cleared)
            if send(f"[Ordium] resolved: {cleared[0].key}", body):
                result["emailed"] = True
    except (OSError, smtplib.SMTPException):
        logger.exception("ops-watch alert email failed; will retry next cycle")
        db.rollback()
        result["error"] = "email failed"
    try:
        if _daily_due(db, now):
            row = db.get(OpsAlertState, DAILY_KEY) or OpsAlertState(key=DAILY_KEY, active=False)
            if send(f"[Ordium] daily report {now.astimezone(ALGIERS):%Y-%m-%d}", report_text(db, now, alerts)):
                result["daily"] = True
            row.last_sent_at = now
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001 - the daily report must never undo alert state
        logger.exception("ops-watch daily report failed")
        db.rollback()
        result["error"] = "daily report failed"
    return result


@command("report", "report [--email]", "stats + health + alerts in one page; --email sends it to you",
         group="Overview", args=(0, 1), details="ordi report\nordi report --email")
def report(ctx, flag: str | None = None) -> None:
    if flag not in (None, "--email"):
        from app.admin.core import Abort
        raise Abort("usage: ordi report [--email]")
    text = report_text(ctx.db, ctx.now)
    ctx.out(text)
    if flag == "--email":
        if not alert_recipient():
            ctx.out(ctx.p.yellow("OPS_ALERT_EMAIL is not set in .env.ec2 - nothing sent"))
        elif send_ops_email(f"[Ordium] report {ctx.now.astimezone(ALGIERS):%Y-%m-%d %H:%M}", text):
            ctx.done(f"sent to {alert_recipient()}")
        else:
            ctx.out(ctx.p.yellow("SMTP is not configured - nothing sent"))


@command("alerts", "alerts", "problems right now, and what ops-watch is tracking", group="Overview")
def alerts(ctx) -> None:
    now_alerts = check(ctx.db, ctx.now)
    ctx.out(ctx.p.bold("Now"))
    for a in now_alerts:
        paint = ctx.p.red if a.severity == "critical" else ctx.p.yellow
        ctx.out(f"  {paint(f'{a.severity:8}')} {a.text}")
    if not now_alerts:
        ctx.out("  " + ctx.p.green("all clear"))
    rows = ctx.db.query(OpsAlertState).filter(OpsAlertState.active.is_(True)).all()
    ctx.out(ctx.p.bold("Tracked by ops-watch"))
    for row in rows:
        sent = f"emailed {stamp(row.last_sent_at)}" if row.last_sent_at else "not emailed"
        ctx.out(f"  {row.key:18} since {stamp(row.first_seen_at)}  {sent}")
    if not rows:
        ctx.out("  none")
    ctx.out(ctx.p.dim(f"alert email: {alert_recipient() or 'not set (OPS_ALERT_EMAIL)'}"))
