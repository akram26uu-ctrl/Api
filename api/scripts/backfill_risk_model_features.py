"""Freeze features for orders created before the risk model existed.

History features are computed "as of" each order's creation (outcomes count
only if they were recorded before it), so they match what a live order would
have had. The store category comes from the snapshot taken at creation.
Rule signals come from the stored assessment; for an order that was later
re-scored the original signals are gone, so they are stored as unknown and
the original score is used (skipping them would drop exactly the linked
fraud cases).

Dry run by default; --apply writes. Resumable: pass the printed cursor.
  python -m scripts.backfill_risk_model_features [--apply] [--limit 2000] [--after <iso>]
"""
from __future__ import annotations

import argparse
import logging
from datetime import datetime

from sqlalchemy import select

from app.db.database import SessionLocal
from app.models.order import Order
from app.models.risk_model import RiskModelFeatures
from app.repositories.order_repository import OrderRepository
from app.repositories.risk_assessment_repository import RiskAssessmentRepository
from app.services.ml.features import FEATURE_SCHEMA_VERSION, build_features, signals_from_events

logger = logging.getLogger("ordium.risk_model")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--after", default=None, help="created_at cursor from the previous run")
    args = parser.parse_args()
    db = SessionLocal()
    counts = {"seen": 0, "rows": 0, "rescored_signals_unknown": 0, "no_assessment": 0, "errors": 0}
    cursor = None
    try:
        has_row = select(RiskModelFeatures.id).where(RiskModelFeatures.order_id == Order.id).exists()
        query = select(Order).where(~has_row).order_by(Order.created_at, Order.id).limit(args.limit)
        if args.after:
            query = query.where(Order.created_at > datetime.fromisoformat(args.after))
        orders = db.scalars(query).all()
        repository, assessments = OrderRepository(db), RiskAssessmentRepository(db)
        for order in orders:
            counts["seen"] += 1
            cursor = order.created_at
            try:
                with db.begin_nested():
                    assessment = assessments.get_latest_for_order(order.id)
                    if assessment is None:
                        counts["no_assessment"] += 1
                        continue
                    stored = (assessment.feature_snapshot.features or {}) if assessment.feature_snapshot else {}
                    original = stored.get("original_assessment")
                    if stored.get("reassessments") or original:
                        signals, rules_score = None, int((original or {}).get("score", assessment.score))
                        counts["rescored_signals_unknown"] += 1
                    else:
                        signals, rules_score = signals_from_events(assessment.events), assessment.score
                    overrides = {"_backfilled": True}
                    category = (stored.get("business_context") or {}).get("merchant_category")
                    if category:
                        overrides["store_category"] = category
                    features = build_features(order, signals=signals, rules_score=rules_score,
                                              repository=repository, overrides=overrides)
                    features["_rules_decision"] = (original or {}).get("decision") or assessment.decision.value
                    db.add(RiskModelFeatures(
                        order_id=order.id, merchant_id=order.merchant_id, environment=order.environment,
                        schema_version=FEATURE_SCHEMA_VERSION, features=features, rules_score=rules_score,
                        created_at=order.created_at,
                    ))
                    db.flush()
                    counts["rows"] += 1
            except Exception:
                counts["errors"] += 1
                logger.exception("backfill failed for order %s", order.id)
        if args.apply:
            db.commit()
        else:
            db.rollback()
        print({**counts, "applied": args.apply, "next_after": cursor.isoformat() if cursor else None})
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
