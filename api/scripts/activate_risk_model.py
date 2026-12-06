"""Activate one trained version by id (it then scores new orders silently).
  python -m scripts.activate_risk_model <version-id> [--force]
--force activates a version that is below the required level.
"""
from __future__ import annotations

import sys
from uuid import UUID

from app.db.database import SessionLocal
from app.models.risk_model import RiskModelVersion
from app.services.ml.training import ActivationRefused, activate


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--force"]
    if len(args) != 1:
        print(__doc__)
        return 2
    db = SessionLocal()
    try:
        version = db.get(RiskModelVersion, UUID(args[0]))
        if version is None:
            print("version not found")
            return 1
        try:
            activate(db, version, force="--force" in sys.argv)
        except ActivationRefused as exc:
            print(f"refused: {exc}")
            return 1
        db.commit()
        print({"active": str(version.id), "ready": (version.report or {}).get("ready")})
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
