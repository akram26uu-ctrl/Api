"""ordi support commands: note, timeline, set."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin_cli import run
from app.db.database import SessionLocal
from app.models.admin_note import AdminNote
from app.models.audit_log import AuditLog
from app.models.billing import BillingPayment
from app.models.enums import MerchantStatus
from app.models.merchant import Merchant
from app.models.order import Order

UTC = timezone.utc


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def merchant(db):
    m = Merchant(name="Support Shop", email=f"sup-{uuid4().hex[:8]}@example.com", status=MerchantStatus.ACTIVE,
                 created_at=datetime.now(UTC) - timedelta(days=30))
    db.add(m)
    db.commit()
    return m


def call(db, *argv, answers=("yes",)):
    lines, queue = [], list(answers)
    code = run(list(argv), db, out=lines.append, ask=lambda _: queue.pop(0), actor="tester")
    return code, "\n".join(lines)


def admin_entries(db, m):
    return db.query(AuditLog).filter(AuditLog.resource_id == str(m.id), AuditLog.action.like("admin.%")).all()


def test_note_add_list_and_show(db, merchant):
    code, out = call(db, "note", merchant.email, "called, wants Pro", "-r", "call")
    assert code == 0, out
    rows = db.query(AdminNote).filter(AdminNote.merchant_id == merchant.id).all()
    assert len(rows) == 1 and rows[0].by == "tester" and rows[0].body == "called, wants Pro"
    entries = admin_entries(db, merchant)
    assert [e.action for e in entries] == ["admin.note"]
    assert entries[0].merchant_id is None and entries[0].metadata_json["reason"] == "call"
    code, out = call(db, "note", merchant.email)
    assert code == 0 and "called, wants Pro" in out and "tester" in out
    code, out = call(db, "show", merchant.email)
    assert "called, wants Pro" in out


def test_note_without_reason_prompts(db, merchant):
    code, out = call(db, "note", merchant.email, "hello", answers=("followup", "yes"))
    assert code == 0, out
    assert admin_entries(db, merchant)[0].metadata_json["reason"] == "followup"


def test_note_cancelled_and_invalid(db, merchant):
    code, out = call(db, "note", merchant.email, "nope", "-r", "x", answers=("no",))
    assert code == 1 and "nothing changed" in out
    assert db.query(AdminNote).filter(AdminNote.merchant_id == merchant.id).count() == 0
    assert admin_entries(db, merchant) == []
    assert call(db, "note", merchant.email, "   ", "-r", "x")[0] == 1
    assert call(db, "note", merchant.email, "x" * 1001, "-r", "x")[0] == 1
    assert call(db, "note", merchant.email)[1] == "no notes"


def test_timeline_in_time_order(db, merchant):
    now = datetime.now(UTC)
    db.add(Order(merchant_id=merchant.id, external_order_id=uuid4().hex[:10], environment="live",
                 total_amount=Decimal("2500"), first_name="A", last_name="B",
                 created_at=now - timedelta(days=20)))
    db.add(BillingPayment(merchant_id=merchant.id, kind="subscription", product_code="starter", interval="month",
                          orders_granted=1000, amount_dzd=2900, status="paid", payment_method="edahabia",
                          livemode=True, created_at=now - timedelta(days=15), paid_at=now - timedelta(days=15)))
    db.commit()
    assert call(db, "suspend", merchant.email, "-r", "fraud")[0] == 0
    db.add(AdminNote(merchant_id=merchant.id, body="left voicemail", by="tester", created_at=now + timedelta(hours=1)))
    db.commit()
    code, out = call(db, "timeline", merchant.email)
    assert code == 0, out
    kinds = [line.split()[2] for line in out.splitlines()]
    assert kinds[0] == "created" and kinds[-1] == "note"
    assert "first live order" in out and "paid starter 2,900 DZD" in out
    assert "suspend by tester: fraud" in out and "left voicemail" in out
    assert kinds.index("order") < kinds.index("payment") < kinds.index("admin") < kinds.index("note")
    stamps = [line[:16] for line in out.splitlines()]
    assert stamps == sorted(stamps)


def test_timeline_plan_dates(db, merchant):
    now = datetime.now(UTC)
    merchant.plan_code = "pro"
    merchant.plan_started_at = now - timedelta(days=5)
    merchant.plan_expires_at = now + timedelta(days=25)
    db.commit()
    out = call(db, "timeline", merchant.email)[1]
    assert "plan pro started" in out and "plan pro ends (upcoming)" in out


def test_set_booleans(db, merchant):
    for key, field in (("shadow", "is_shadow_mode_enabled"), ("whatsapp", "whatsapp_confirmation_enabled"),
                       ("whatsapp-auto", "whatsapp_auto_update_status")):
        db.refresh(merchant)
        new = "off" if getattr(merchant, field) else "on"
        code, out = call(db, "set", merchant.email, key, new, "-r", "t")
        assert code == 0, out
        assert f"-> {new}" in out
        db.refresh(merchant)
        assert getattr(merchant, field) is (new == "on")
        code, out = call(db, "set", merchant.email, key, new, "-r", "t")
        assert code == 1 and "already" in out
    assert call(db, "set", merchant.email, "shadow", "maybe", "-r", "t")[0] == 1


def test_set_numbers_times_category(db, merchant):
    assert call(db, "set", merchant.email, "attempts", "6", "-r", "t")[0] == 0
    assert call(db, "set", merchant.email, "attempts", "11", "-r", "t")[0] == 1
    assert call(db, "set", merchant.email, "attempts", "x", "-r", "t")[0] == 1
    assert call(db, "set", merchant.email, "retry-minutes", "30", "-r", "t")[0] == 0
    assert call(db, "set", merchant.email, "retry-minutes", "10", "-r", "t")[0] == 1
    assert call(db, "set", merchant.email, "call-start", "09:30", "-r", "t")[0] == 0
    assert call(db, "set", merchant.email, "call-start", "25:00", "-r", "t")[0] == 1
    assert call(db, "set", merchant.email, "call-start", "9am", "-r", "t")[0] == 1
    code, out = call(db, "set", merchant.email, "call-start", "22:00", "-r", "t")
    assert code == 1 and "before" in out
    assert call(db, "set", merchant.email, "call-end", "20:15", "-r", "t")[0] == 0
    assert call(db, "set", merchant.email, "call-end", "09:00", "-r", "t")[0] == 1
    assert call(db, "set", merchant.email, "category", "Fashion", "-r", "t")[0] == 0
    db.refresh(merchant)
    assert (merchant.confirmation_max_attempts, merchant.confirmation_retry_minutes) == (6, 30)
    assert (merchant.confirmation_call_start, merchant.confirmation_call_end) == ("09:30", "20:15")
    assert merchant.primary_business_category
    entries = [e for e in admin_entries(db, merchant) if e.action == "admin.setting"]
    assert len(entries) == 5 and all(e.merchant_id is None for e in entries)
    assert {e.metadata_json["key"] for e in entries} == {"attempts", "retry-minutes", "call-start", "call-end", "category"}


def test_set_unknown_key_and_cancel(db, merchant):
    code, out = call(db, "set", merchant.email, "colour", "red", "-r", "t")
    assert code == 1 and "valid keys" in out and "shadow" in out
    code, out = call(db, "set", merchant.email, "attempts", "7", "-r", "t", answers=("no",))
    assert code == 1
    db.refresh(merchant)
    assert merchant.confirmation_max_attempts != 7
    assert admin_entries(db, merchant) == []
