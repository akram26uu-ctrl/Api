"""The learned risk model runs silently: frozen features, pure-Python scoring,
no effect on any score or decision."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.database import SessionLocal
from app.main import app
from app.models.enums import MerchantStatus, OrderStatus
from app.models.merchant import Merchant
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.risk_model import RiskModelFeatures, RiskModelVersion
from app.repositories.order_repository import OrderRepository
from app.services.api_key_service import ApiKeyService
from app.services.ml import scorer
from app.services.ml.features import FEATURE_SCHEMA_VERSION, NUMERIC_FEATURES, CATEGORICAL_FEATURES, build_features
from app.services.ml.model import RiskModel, auc, isotonic_points, at_flag_rate

client = TestClient(app)


def _key(db, scopes=None):
    merchant = Merchant(name="ML", email=f"ml-{uuid4()}@ordium.local", status=MerchantStatus.ACTIVE,
                        primary_business_category="fashion")
    db.add(merchant)
    db.flush()
    _, raw = ApiKeyService(db).create_key(merchant=merchant, name="ml", environment="live", scopes=scopes)
    db.commit()
    return merchant, {"Authorization": f"Bearer {raw}"}


def _post(headers, phone=None, **extra):
    body = {
        "external_order_id": f"ml-{uuid4()}", "first_name": "Rania", "last_name": "Bouzid",
        "phone": phone or f"0665{uuid4().int % 10**6:06d}", "wilaya": "Oran", "commune": "Es Senia",
        "address": "3 Rue Larbi Ben Mhidi", "total_amount": "6200.00", "currency": "DZD",
        "items": [{"product_name": "Robe", "product_category": "fashion", "quantity": 2, "unit_price": "3100.00"}],
    }
    body.update(extra)
    response = client.post("/api/v1/orders", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _stump(feature_names, feature: str, threshold: float, low: float, high: float) -> dict:
    """A one-split LightGBM-style dump: feature <= threshold -> low, else high."""
    return {
        "feature_names": feature_names, "categorical": {}, "calibration": None,
        "lgb": {"tree_info": [{"tree_structure": {
            "split_feature": feature_names.index(feature), "threshold": threshold, "decision_type": "<=",
            "default_left": True, "missing_type": "NaN", "internal_value": 0.0,
            "left_child": {"leaf_value": low}, "right_child": {"leaf_value": high},
        }}]},
    }


@pytest.fixture(autouse=True)
def _fresh_model_cache():
    scorer.reset_cache()
    yield
    scorer.reset_cache()


def test_every_order_gets_a_frozen_feature_row():
    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        body = _post(headers)
        row = db.query(RiskModelFeatures).filter_by(order_id=UUID(body["order_id"])).one()
        assert row.schema_version == FEATURE_SCHEMA_VERSION
        assert row.rules_score == body["risk"]["score"]
        assert row.ml_probability is None  # no active model yet
        f = row.features
        assert f["wilaya_code"] == "31" and f["store_category"] == "fashion" and f["product_category"] == "fashion"
        assert f["total_quantity"] == 2 and f["address_level"] == 2 and f["buyer_previous_orders"] == 0
        assert set(NUMERIC_FEATURES) | set(CATEGORICAL_FEATURES) <= set(f)
    finally:
        db.close()


def test_history_features_only_see_what_was_known_at_creation():
    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        phone = f"0665{uuid4().int % 10**6:06d}"
        earlier = db.get(Order, UUID(_post(headers, phone=phone)["order_id"]))
        earlier.created_at = datetime.now(timezone.utc) - timedelta(days=3)
        db.commit()
        second = db.get(Order, UUID(_post(headers, phone=phone, total_amount="7000.00")["order_id"]))
        frozen = db.query(RiskModelFeatures).filter_by(order_id=second.id).one().features
        assert frozen["buyer_previous_orders"] == 1 and frozen["buyer_bad"] == 0
        # The refusal is recorded an hour later, with an occurred_at backdated
        # to before the second order: still not known at the second order.
        earlier.status = OrderStatus.RETURNED
        db.add(OrderOutcome(order_id=earlier.id, outcome_status="returned", reason="customer_refused",
                            occurred_at=datetime.now(timezone.utc) - timedelta(days=2),
                            created_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        db.commit()
        again = build_features(second, signals={}, rules_score=0, repository=OrderRepository(db))
        assert again["buyer_bad"] == 0 and again["buyer_previous_orders"] == 1
        # A later order does see it.
        third = db.get(Order, UUID(_post(headers, phone=phone, total_amount="7100.00")["order_id"]))
        third.created_at = datetime.now(timezone.utc) + timedelta(hours=2)
        db.flush()
        assert build_features(third, signals={}, rules_score=0, repository=OrderRepository(db))["buyer_bad"] == 1
    finally:
        db.close()


def test_active_model_scores_silently_and_changes_nothing():
    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        names = list(NUMERIC_FEATURES) + list(CATEGORICAL_FEATURES)
        version = RiskModelVersion(status="active", feature_schema_version=FEATURE_SCHEMA_VERSION,
                                   model=_stump(names, "amount", 5000.0, -3.0, 3.0), report={"ready": False},
                                   trained_on=0, activated_at=datetime.now(timezone.utc))
        db.add(version)
        db.commit()
        body = _post(headers)  # amount 6200 > 5000 -> high branch
        row = db.query(RiskModelFeatures).filter_by(order_id=UUID(body["order_id"])).one()
        assert row.ml_probability == pytest.approx(1 / (1 + 2.718281828459045 ** -3), rel=1e-6)
        assert row.ml_model_version_id == version.id
        assert row.features["_ml_drivers"][0]["feature"] == "amount"
        # Silent: the response and the stored assessment are the rules' alone.
        assert body["risk"]["score"] == row.rules_score
        assert all(not e["event_type"].startswith("ml") for e in body["risk"]["events"])
        assert "ml" not in str(body["risk"].get("explanation", {})).lower().split("'")[1::2]
        db.delete(version)
        db.commit()
    finally:
        db.close()


def test_broken_model_never_breaks_an_order():
    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        version = RiskModelVersion(status="active", feature_schema_version=FEATURE_SCHEMA_VERSION,
                                   model={"feature_names": ["amount"], "lgb": {"tree_info": [{"tree_structure": {}}]}},
                                   report={}, trained_on=0, activated_at=datetime.now(timezone.utc))
        db.add(version)
        db.commit()
        body = _post(headers)
        assert body["risk"]["decision"] in {"allow", "review", "reject"}
        assert db.query(RiskModelFeatures).filter_by(order_id=UUID(body["order_id"])).count() == 0
        db.delete(version)
        db.commit()
    finally:
        db.close()


def test_tree_walk_handles_missing_and_categorical_splits():
    names = ["a", "wilaya_code"]
    artifact = {
        "feature_names": names, "categorical": {"wilaya_code": {"11": 0, "16": 1, "31": 2}}, "calibration": None,
        "lgb": {"tree_info": [
            {"tree_structure": {"split_feature": 0, "threshold": 1.5, "decision_type": "<=", "default_left": False,
                                "missing_type": "NaN", "internal_value": 0.0,
                                "left_child": {"leaf_value": -1.0}, "right_child": {"leaf_value": 1.0}}},
            {"tree_structure": {"split_feature": 1, "threshold": "0||2", "decision_type": "==", "default_left": False,
                                "missing_type": "NaN", "internal_value": 0.0,
                                "left_child": {"leaf_value": 0.5}, "right_child": {"leaf_value": -0.5}}},
        ]},
    }
    model = RiskModel(artifact)
    assert model.raw_score(model.vector({"a": 1.0, "wilaya_code": "11"})) == pytest.approx(-0.5)
    assert model.raw_score(model.vector({"a": None, "wilaya_code": "16"})) == pytest.approx(0.5)  # NaN -> right
    assert model.raw_score(model.vector({"a": 2.0, "wilaya_code": "99"})) == pytest.approx(0.5)   # unknown -> right
    # LightGBM >= 3: NaN goes right in a categorical split even when missing_type is None.
    artifact["lgb"]["tree_info"][1]["tree_structure"]["missing_type"] = "None"
    model = RiskModel(artifact)
    assert model.raw_score(model.vector({"a": 2.0, "wilaya_code": None})) == pytest.approx(0.5)
    # The stored artifact is never modified (it must stay JSON).
    import json
    json.dumps(artifact)

def test_metric_helpers():
    assert auc([0.1, 0.4, 0.35, 0.8], [0, 0, 1, 1]) == pytest.approx(0.75)
    assert auc([1, 1], [1, 1]) is None
    points = isotonic_points([0.1, 0.2, 0.3, 0.4], [0, 1, 0, 1])
    model = RiskModel({"feature_names": [], "lgb": {"tree_info": []}, "calibration": points})
    assert model.calibrate(0.05) == 0.0 and model.calibrate(0.45) == 1.0
    assert at_flag_rate([0.9, 0.1, 0.8, 0.2], [1, 0, 0, 0], 0.5) == {"flagged": 2, "precision": 0.5, "recall": 1.0}
    # Equal scores are pooled: four orders at 0.5, half bad -> 0.5, not 1.0.
    tied = RiskModel({"feature_names": [], "lgb": {"tree_info": []},
                      "calibration": isotonic_points([0.5, 0.5, 0.5, 0.5, 0.9], [0, 0, 1, 1, 1])})
    assert tied.calibrate(0.5) == pytest.approx(0.5)


def test_dataset_labels_and_exclusions():
    from app.services.ml.training import load_dataset

    db = SessionLocal()
    try:
        merchant, headers = _key(db)
        old = datetime.now(timezone.utc) - timedelta(days=30)
        cases = [("delivered", None, "allow", 0), ("returned", "customer_refused", "allow", 1),
                 ("cancelled", "fake_order", "allow", 1), ("cancelled", "fake_order", "review", None),
                 ("cancelled", "out_of_stock", "allow", None)]
        expected = {}
        for status, reason, decision, label in cases:
            order = db.get(Order, UUID(_post(headers)["order_id"]))
            expected[order.id] = label
            order.created_at = old
            row = db.query(RiskModelFeatures).filter_by(order_id=order.id).one()
            row.features = {**row.features, "_rules_decision": decision}
            row.created_at = old
            db.add(OrderOutcome(order_id=order.id, outcome_status=status, reason=reason))
        recent = db.get(Order, UUID(_post(headers)["order_id"]))  # too young to train on
        db.add(OrderOutcome(order_id=recent.id, outcome_status="delivered"))
        db.commit()
        got = {r["order_id"]: r["label"] for r in load_dataset(db) if r["order_id"] in expected or r["order_id"] == recent.id}
        assert got == {order_id: label for order_id, label in expected.items() if label is not None}
    finally:
        db.close()


def test_activation_is_guarded():
    from app.services.ml.training import ActivationRefused, activate

    db = SessionLocal()
    try:
        names = list(NUMERIC_FEATURES) + list(CATEGORICAL_FEATURES)
        not_ready = RiskModelVersion(status="candidate", feature_schema_version=FEATURE_SCHEMA_VERSION,
                                     model=_stump(names, "amount", 1.0, 0.0, 0.0), report={"ready": False}, trained_on=0)
        other_schema = RiskModelVersion(status="candidate", feature_schema_version="ml-features-v0",
                                        model=_stump(names, "amount", 1.0, 0.0, 0.0), report={"ready": True}, trained_on=0)
        db.add_all([not_ready, other_schema])
        db.flush()
        with pytest.raises(ActivationRefused):
            activate(db, not_ready)
        with pytest.raises(ActivationRefused):
            activate(db, other_schema, force=True)
        activate(db, not_ready, force=True)
        second = RiskModelVersion(status="candidate", feature_schema_version=FEATURE_SCHEMA_VERSION,
                                  model=_stump(names, "amount", 1.0, 0.0, 0.0), report={"ready": True}, trained_on=0)
        db.add(second)
        db.flush()
        activate(db, second)
        assert not_ready.status == "retired" and second.status == "active"
    finally:
        db.rollback()
        db.close()


def test_status_endpoint():
    db = SessionLocal()
    try:
        merchant, headers = _key(db, scopes=["orders:write", "metrics:read"])
        _post(headers)
        data = client.get("/api/v1/metrics/learned-model", headers=headers).json()
        assert data["mode"] == "silent"
        assert data["merchant"]["orders_recorded"] == 1 and data["merchant"]["comparison"] is None
        assert data["required_level"]["min_labelled_orders"] == 500
    finally:
        db.close()


def test_training_learns_a_planted_pattern_and_matches_lightgbm():
    """Synthetic outcomes: orders to wilaya 11 in category 'phones' are refused.
    Runs in the trainer image only (numpy + lightgbm)."""
    pytest.importorskip("lightgbm", reason="training runs in the trainer image")
    import random

    import numpy as np

    from app.services.ml.training import train

    rng = random.Random(3)
    rows = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(3000):
        wilaya = rng.choice(["11", "16", "31", "25"])
        category = rng.choice(["phones", "fashion", "beauty"])
        rules = rng.randint(0, 60)
        bad = (wilaya == "11" and category == "phones" and rng.random() < 0.85) or rng.random() < 0.05
        features = {name: 0 for name in NUMERIC_FEATURES}
        features.update(amount=rng.uniform(1000, 20000), rules_score=rules, wilaya_code=wilaya,
                        product_category=category, store_category="general", source="api", delivery_type="home",
                        buyer_bad_rate=None if i % 7 == 0 else rng.random())
        rows.append({"features": features, "rules_score": rules, "label": int(bad),
                     "created_at": start + timedelta(hours=i)})

    artifact, report, booster = train(rows, return_booster=True)
    assert artifact is not None
    import json
    json.loads(json.dumps(artifact))  # storable after being evaluated
    # 5% of orders are bad at random, so the planted pattern caps AUC near 0.8;
    # the rules score here carries no information about it.
    assert report["ml_auc"] > 0.72 and report["ml_auc"] > report["rules_auc"]
    assert report["ready"] is True
    assert {f["feature"] for f in report["top_features"][:3]} & {"wilaya_code", "product_category"}

    # The pure-Python tree walk gives LightGBM's own raw scores.
    model = RiskModel(artifact)
    sample = rows[:300]
    matrix = np.array([model.vector(r["features"]) for r in sample], dtype=float)
    expected = booster.predict(matrix, raw_score=True, num_iteration=booster.best_iteration or None)
    ours = [model.raw_score(model.vector(r["features"])) for r in sample]
    assert max(abs(a - b) for a, b in zip(ours, expected)) < 1e-9
