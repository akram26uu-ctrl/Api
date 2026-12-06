"""Silent scoring with the active model, and the frozen per-order feature row."""
from __future__ import annotations

import logging
import threading
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.risk_model import RiskModelFeatures, RiskModelVersion
from app.repositories.order_repository import OrderRepository
from app.services.ml.features import FEATURE_SCHEMA_VERSION, build_features, signals_from_events
from app.services.ml.model import RiskModel

logger = logging.getLogger("ordium.risk_model")

_CACHE_SECONDS = 300
_lock = threading.Lock()
# -inf, not 0.0: time.monotonic() counts from host boot, so within 5 minutes
# of a reboot a 0.0 start would read as "checked recently" and skip the model.
_NEVER = float("-inf")
_cache: dict = {"checked_at": _NEVER, "version_id": None, "model": None}


def reset_cache() -> None:
    with _lock:
        _cache.update(checked_at=_NEVER, version_id=None, model=None)


def active_model(db: Session) -> tuple[object | None, RiskModel | None]:
    """(version id, model) of the active version, re-checked every 5 minutes."""
    now = time.monotonic()
    with _lock:
        if now - _cache["checked_at"] < _CACHE_SECONDS:
            return _cache["version_id"], _cache["model"]
    row = db.execute(
        select(RiskModelVersion.id, RiskModelVersion.feature_schema_version)
        .where(RiskModelVersion.status == "active")
        .order_by(RiskModelVersion.activated_at.desc())
        .limit(1)
    ).first()
    version_id, model = None, None
    if row is not None and row.feature_schema_version == FEATURE_SCHEMA_VERSION:
        with _lock:
            cached_same = _cache["version_id"] == row.id and _cache["model"] is not None
            model = _cache["model"] if cached_same else None
        if model is None:
            try:
                model = RiskModel(db.get(RiskModelVersion, row.id).model)
            except Exception:
                # A broken artifact: remember the failure for the cache period
                # instead of reloading and logging on every order.
                logger.exception("risk model version %s could not be loaded", row.id)
                model = None
        version_id = row.id if model is not None else None
    with _lock:
        _cache.update(checked_at=now, version_id=version_id, model=model)
    return version_id, model


def record_order_features(db: Session, order: Order, events, rules_score: int,
                          rules_decision: str | None = None) -> RiskModelFeatures | None:
    """Freeze this order's features and the active model's silent estimate.

    Runs once, when the order is first assessed. Never allowed to affect the
    order: any failure is logged and the order goes on without it.
    """
    try:
        with db.begin_nested():
            if db.scalar(select(RiskModelFeatures.id).where(RiskModelFeatures.order_id == order.id)) is not None:
                return None
            features = build_features(
                order, signals=signals_from_events(events), rules_score=rules_score,
                repository=OrderRepository(db),
            )
            # Not a model input: lets training tell cancellations the rules caused.
            features["_rules_decision"] = rules_decision
            version_id, model = active_model(db)
            probability = None
            if model is not None:
                probability, drivers = model.predict(features)
                features = {**features, "_ml_drivers": drivers}
            row = RiskModelFeatures(
                order_id=order.id, merchant_id=order.merchant_id, environment=order.environment,
                schema_version=FEATURE_SCHEMA_VERSION, features=features, rules_score=int(rules_score),
                ml_probability=probability, ml_model_version_id=version_id,
            )
            db.add(row)
            db.flush()
            return row
    except Exception:
        logger.exception("risk model features failed for order %s", order.id)
        return None
