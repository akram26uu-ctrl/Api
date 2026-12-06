"""Autouse fixture for the ordi admin tests: removes the rows each test created.

The test suite shares one SQLite database; left-over shipments, notifications or an
active risk model from these tests would otherwise be picked up by worker tests.
Import it into a test module with:  from tests.admin_cleanup import admin_cleanup  # noqa: F401
"""
import pytest

from app.db.database import SessionLocal
from app.models.billing import BillingPayment, CreditLot
from app.models.notification import Notification
from app.models.order import Order
from app.models.risk_assessment import RiskAssessment
from app.models.risk_model import AIReview, RiskModelFeatures, RiskModelVersion
from app.models.shipment import Shipment
from app.models.store_order_backlog import StoreOrderBacklog
from app.models.webhook_delivery import WebhookDelivery
from app.models.whatsapp_message import WhatsAppMessage

# Children first.
MODELS = (Notification, WhatsAppMessage, AIReview, RiskModelFeatures, RiskAssessment, Shipment, WebhookDelivery,
          StoreOrderBacklog, CreditLot, BillingPayment, Order, RiskModelVersion)


@pytest.fixture(autouse=True)
def admin_cleanup():
    db = SessionLocal()
    before = {model: {row[0] for row in db.query(model.id)} for model in MODELS}
    db.close()
    yield
    db = SessionLocal()
    try:
        for model in MODELS:
            new = [row[0] for row in db.query(model.id) if row[0] not in before[model]]
            if new:
                db.query(model).filter(model.id.in_(new)).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
