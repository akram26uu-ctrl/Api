"""ordi risk module: phone lookup, block/trust lists, risk overview, model versions."""
import random
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.admin_cleanup import admin_cleanup  # noqa: F401

from app.admin_cli import run
from app.db.database import SessionLocal
from app.models.audit_log import AuditLog
from app.models.enums import MerchantStatus, OrderStatus, RiskDecision
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.phone_identifier import PhoneIdentifier
from app.models.phone_list_entry import PhoneListEntry
from app.models.risk_assessment import RiskAssessment
from app.models.risk_model import RiskModelVersion
from app.services.ml.features import FEATURE_SCHEMA_VERSION


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


def _merchant(db):
    m = Merchant(name="Risk Shop", email=f"risk-{uuid4().hex[:8]}@example.com", status=MerchantStatus.ACTIVE)
    db.add(m)
    db.commit()
    return m


@pytest.fixture
def merchant(db):
    return _merchant(db)


@pytest.fixture
def number():
    return "05" + "".join(random.choice("0123456789") for _ in range(8))


def call(db, *argv, answers=("yes",)):
    lines, queue = [], list(answers)
    code = run(list(argv), db, out=lines.append, ask=lambda _: queue.pop(0), actor="tester")
    return code, "\n".join(lines)


def _order(db, m, ident, env="live", status=OrderStatus.PENDING, decision=None):
    o = Order(merchant_id=m.id, external_order_id=uuid4().hex[:10], environment=env, status=status,
              total_amount=Decimal("1000"), first_name="A", last_name="B", phone_identifier_id=ident.id)
    db.add(o)
    db.commit()
    if decision:
        db.add(RiskAssessment(order_id=o.id, score=50, decision=decision, model_version="t", rules_version="t"))
        db.commit()
    return o


def test_phone_across_merchants(db, number):
    m1, m2 = _merchant(db), _merchant(db)
    ident = PhoneIdentifier(phone=number)
    db.add(ident)
    db.commit()
    _order(db, m1, ident, decision=RiskDecision.ALLOW)
    _order(db, m1, ident, status=OrderStatus.RETURNED, decision=RiskDecision.REVIEW)
    _order(db, m2, ident, env="test")
    db.add(PhoneListEntry(merchant_id=m2.id, phone=number, list_type="block", note="x"))
    db.commit()
    code, out = call(db, "phone", "+213" + number[1:])
    assert code == 0, out
    assert number in out and "••" in out
    assert "orders 3 total   live 2   test 1" in out
    assert "returned 1" in out and "allow 1" in out and "review 1" in out
    assert m1.email in out and m2.email in out and "block" in out


def test_phone_invalid_and_unknown(db, number):
    assert call(db, "phone", "12")[0] == 1
    assert call(db, "phone", "05ab123456")[0] == 1
    code, out = call(db, "phone", number)
    assert code == 0 and "not seen" in out


def test_blocklist_add_remove_and_move(db, merchant, number):
    code, out = call(db, "blocklist", merchant.email, "add", number, "fake orders", "-r", "abuse")
    assert code == 0, out
    e = db.query(PhoneListEntry).filter_by(merchant_id=merchant.id, phone=number).one()
    assert e.list_type == "block" and e.note == "fake orders"
    assert call(db, "blocklist", merchant.email, "add", number, "-r", "again")[0] == 1
    code, out = call(db, "blocklist", merchant.email)
    assert code == 0 and "fake orders" in out and number not in out
    code, out = call(db, "blocklist")
    assert code == 0 and "merchants" in out
    code, out = call(db, "blocklist", merchant.email, "remove", number, "-r", "mistake")
    assert code == 0, out
    db.expire_all()
    assert db.query(PhoneListEntry).filter_by(merchant_id=merchant.id, phone=number).count() == 0
    assert call(db, "blocklist", merchant.email, "remove", number, "-r", "x")[0] == 1
    actions = {a.action for a in db.query(AuditLog).filter(AuditLog.action.like("admin.blocklist_%")).all()}
    assert {"admin.blocklist_add", "admin.blocklist_remove"} <= actions
    assert call(db, "blocklist", merchant.email, "add", "123", "-r", "x")[0] == 1
    assert call(db, "blocklist", merchant.email, "add", number, "n" * 201, "-r", "x")[0] == 1
    assert call(db, "blocklist", merchant.email, "zap", number)[0] == 1


def test_blocklist_trust_moves_to_block_and_no_cancels(db, merchant, number):
    db.add(PhoneListEntry(merchant_id=merchant.id, phone=number, list_type="trust"))
    db.commit()
    code, out = call(db, "blocklist", merchant.email, "add", number, "-r", "r", answers=("no",))
    assert code == 1 and "cancelled" in out
    assert "moves from the trust list to the block list" in out
    db.expire_all()
    assert db.query(PhoneListEntry).filter_by(merchant_id=merchant.id, phone=number).one().list_type == "trust"
    code, out = call(db, "blocklist", merchant.email, "add", number, "-r", "r")
    assert code == 0, out
    db.expire_all()
    rows = db.query(PhoneListEntry).filter_by(merchant_id=merchant.id, phone=number).all()
    assert len(rows) == 1 and rows[0].list_type == "block"
    # a trusted phone cannot be "removed" from the block list
    db.add(PhoneListEntry(merchant_id=merchant.id, phone="0" + number[1:9] + "9", list_type="trust"))
    db.commit()
    assert call(db, "blocklist", merchant.email, "remove", "0" + number[1:9] + "9", "-r", "r")[0] == 1


def test_risk_output(db, merchant, number):
    ident = PhoneIdentifier(phone=number)
    db.add(ident)
    db.commit()
    _order(db, merchant, ident, decision=RiskDecision.REJECT, status=OrderStatus.CANCELLED)
    _order(db, merchant, ident, decision=RiskDecision.ALLOW)
    code, out = call(db, "risk", "7")
    assert code == 0, out
    assert "Risk, last 7 days" in out and "allow" in out and "reject" in out
    assert "Shadow mode merchants" in out and "AI reviews" in out
    # The list is capped at 50 in a shared test DB: ours is shown, or counted in "and N more".
    assert merchant.email in out or "more" in out
    assert call(db, "risk")[0] == 0
    assert call(db, "risk", "0")[0] == 1
    assert call(db, "risk", "x")[0] == 1


def _version(db, ready, schema=FEATURE_SCHEMA_VERSION, **report):
    v = RiskModelVersion(status="candidate", feature_schema_version=schema,
                         model={"feature_names": [], "lgb": {"tree_info": []}},
                         report={"ready": ready, **report}, trained_on=1234)
    db.add(v)
    db.commit()
    return v


def test_model_list_and_activate(db):
    ready, notready = _version(db, True, auc=0.81234), _version(db, False)
    code, out = call(db, "model")
    assert code == 0 and ready.id.hex[:8] in out and "auc 0.812" in out
    # below the required level: refused unless forced
    code, out = call(db, "model", "activate", notready.id.hex[:8], "-r", "try")
    assert code == 1 and "refused: version is below the required level" in out
    code, out = call(db, "model", "activate", ready.id.hex[:8], "-r", "go")
    assert code == 0, out
    db.expire_all()
    assert db.get(RiskModelVersion, ready.id).status == "active"
    code, out = call(db, "model", "activate", notready.id.hex[:8], "--force", "-r", "force")
    assert code == 0, out
    db.expire_all()
    assert db.get(RiskModelVersion, notready.id).status == "active"
    assert db.get(RiskModelVersion, ready.id).status == "retired"
    entry = db.query(AuditLog).filter(AuditLog.action == "admin.model_activate",
                                      AuditLog.resource_id == str(notready.id)).one()
    assert entry.metadata_json["force"] is True and entry.metadata_json["reason"] == "force"


def test_model_activate_refusals_and_usage(db):
    bad = _version(db, True, schema="other-schema")
    code, out = call(db, "model", "activate", bad.id.hex[:8], "-r", "x")
    assert code == 1 and "feature schema mismatch" in out
    assert call(db, "model", "bogus")[0] == 1
    assert call(db, "model", "activate")[0] == 1
    assert call(db, "model", "activate", "zzzz")[0] == 1
