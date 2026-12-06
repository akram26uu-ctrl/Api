"""Train the silent risk model on frozen features + recorded outcomes.

Runs in the trainer image (numpy + lightgbm), e.g. weekly:
  docker compose --profile trainer run --rm risk-model-trainer
A new version is stored as ``candidate``; with --activate-if-ready it becomes
the active (still silent) model only when it reaches the required level and
is at least as good as the current one.
"""
from __future__ import annotations

import argparse
import json
import logging

from sqlalchemy import select

from app.db.database import SessionLocal
from app.models.risk_model import RiskModelVersion
from app.services.ml.training import MIN_LABELLED, load_dataset, save_version, train

logger = logging.getLogger("ordium.risk_model")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", default="live", choices=["live", "test"])
    parser.add_argument("--activate-if-ready", action="store_true")
    parser.add_argument("--min-labelled", type=int, default=MIN_LABELLED)
    args = parser.parse_args()
    db = SessionLocal()
    try:
        rows = load_dataset(db, environment=args.environment, data_origin="real" if args.environment == "live" else "test")
        active = db.scalar(select(RiskModelVersion).where(RiskModelVersion.status == "active"))
        artifact, report = train(rows, min_labelled=args.min_labelled,
                                 current_artifact=active.model if active is not None else None)
        if artifact is not None:
            version = save_version(db, artifact, report, activate_if_ready=args.activate_if_ready)
            report = {**report, "version_id": str(version.id), "status": version.status}
            db.commit()
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception:
        db.rollback()
        logger.exception("risk model training failed")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
