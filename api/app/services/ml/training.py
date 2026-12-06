"""Training of the silent risk model (needs numpy + lightgbm: trainer image only)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.outcomes import BAD_OUTCOME_STATUSES, NON_BAD_REASONS, is_bad_outcome
from app.models.order import Order
from app.models.order_outcome import OrderOutcome
from app.models.risk_model import RiskModelFeatures, RiskModelVersion
from app.services.ml.features import CATEGORICAL_FEATURES, FEATURE_SCHEMA_VERSION, NUMERIC_FEATURES
from app.services.ml.model import RiskModel, at_flag_rate, auc, isotonic_points

# "Ready" means good enough to be trusted with a role in decisions. Until
# then the model only learns and its estimates are only compared.
MIN_LABELLED = 500
MIN_TEST_POSITIVES = 30
MIN_AUC = 0.75
VOCAB_MIN_COUNT = 5
# Returns take days to come back; cancellations come back in hours. Training
# only on orders old enough for both keeps the test period from being
# dominated by the fastest (cancelled) outcomes.
MIN_ORDER_AGE_DAYS = 14
RULES_REVIEW_THRESHOLD = 50

PARAMS = {
    "objective": "binary",
    "learning_rate": 0.05,
    "num_leaves": 15,
    "min_data_in_leaf": 20,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "is_unbalance": True,
    "verbose": -1,
    "seed": 7,
    "deterministic": True,
    "num_threads": 1,
}
MAX_ROUNDS = 400


def load_dataset(db: Session, environment: str = "live", data_origin: str = "real",
                 min_age_days: int = MIN_ORDER_AGE_DAYS) -> list[dict]:
    """Labelled rows, oldest first: frozen features + 0/1 label.

    A cancellation of an order the rules had already sent to review/reject is
    not used: the merchant may have cancelled *because* of the rules, and
    learning from it would only teach the model to copy them."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=min_age_days)
    statement = (
        select(RiskModelFeatures.order_id, RiskModelFeatures.features, RiskModelFeatures.rules_score,
               RiskModelFeatures.created_at,
               OrderOutcome.outcome_status, OrderOutcome.reason)
        .join(Order, Order.id == RiskModelFeatures.order_id)
        .join(OrderOutcome, OrderOutcome.order_id == Order.id)
        .where(
            RiskModelFeatures.environment == environment,
            RiskModelFeatures.schema_version == FEATURE_SCHEMA_VERSION,
            Order.data_origin == data_origin,
            Order.created_at <= cutoff,
        )
        .order_by(RiskModelFeatures.created_at, RiskModelFeatures.id)
    )
    rows = []
    for order_id, features, rules_score, created_at, status, reason in db.execute(statement).all():
        if status in BAD_OUTCOME_STATUSES and reason in NON_BAD_REASONS:
            continue  # explained by stock / our own decision: no label
        if status == "cancelled" and (features or {}).get("_rules_decision") in ("review", "reject"):
            continue  # possibly cancelled because the rules flagged it
        rows.append({
            "order_id": order_id, "features": features, "rules_score": int(rules_score), "created_at": created_at,
            "label": int(is_bad_outcome(status, reason)),
        })
    return rows


def _vocabulary(rows: list[dict]) -> dict[str, dict[str, int]]:
    vocab: dict[str, dict[str, int]] = {}
    for name in CATEGORICAL_FEATURES:
        counts: dict[str, int] = {}
        for row in rows:
            value = row["features"].get(name)
            if value is not None:
                counts[str(value)] = counts.get(str(value), 0) + 1
        kept = sorted(v for v, c in counts.items() if c >= VOCAB_MIN_COUNT)
        vocab[name] = {value: i for i, value in enumerate(kept)}
    return vocab


def train(rows: list[dict], *, min_labelled: int = MIN_LABELLED, return_booster: bool = False,
          current_artifact: dict | None = None):
    """(artifact or None, report[, booster]). Time split 60% train / 20% calibration / 20% test."""
    import lightgbm as lgb  # trainer image only
    import numpy as np

    positives = sum(r["label"] for r in rows)
    report: dict = {
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "labelled_orders": len(rows),
        "bad_orders": positives,
        "requirements": {"min_labelled": min_labelled, "min_test_positives": MIN_TEST_POSITIVES, "min_auc": MIN_AUC,
                         "must_beat_rules": True},
    }
    if len(rows) < min_labelled or positives < 10 or positives == len(rows):
        report.update(ready=False, reason="not_enough_labelled_orders")
        return (None, report, None) if return_booster else (None, report)

    n = len(rows)
    train_rows, cal_rows, test_rows = rows[: int(n * 0.6)], rows[int(n * 0.6): int(n * 0.8)], rows[int(n * 0.8):]
    vocab = _vocabulary(train_rows)
    feature_names = list(NUMERIC_FEATURES) + list(CATEGORICAL_FEATURES)
    encoder = RiskModel({"feature_names": feature_names, "categorical": vocab, "lgb": {"tree_info": []}})

    def matrix(part):
        return np.array([encoder.vector(r["features"]) for r in part], dtype=float), np.array([r["label"] for r in part])

    x_train, y_train = matrix(train_rows)
    x_cal, y_cal = matrix(cal_rows)
    categorical_index = [feature_names.index(name) for name in CATEGORICAL_FEATURES]
    booster = lgb.train(
        PARAMS,
        lgb.Dataset(x_train, y_train, feature_name=feature_names, categorical_feature=categorical_index, free_raw_data=False),
        num_boost_round=MAX_ROUNDS,
        valid_sets=[lgb.Dataset(x_cal, y_cal, categorical_feature=categorical_index)],
        callbacks=[lgb.early_stopping(30, verbose=False)],
    )
    dump = booster.dump_model(num_iteration=booster.best_iteration or None)
    artifact = {"feature_names": feature_names, "categorical": vocab, "lgb": dump, "calibration": None}

    model = RiskModel(artifact)
    raw_cal = [model.predict(r["features"])[0] for r in cal_rows]
    artifact["calibration"] = isotonic_points(raw_cal, [r["label"] for r in cal_rows])
    model = RiskModel(artifact)

    test_labels = [r["label"] for r in test_rows]
    ml_scores = [model.predict(r["features"])[0] for r in test_rows]
    rules_scores = [float(r["rules_score"]) for r in test_rows]
    rules_flag_rate = sum(1 for s in rules_scores if s >= RULES_REVIEW_THRESHOLD) / len(rules_scores)
    ml_auc, rules_auc = auc(ml_scores, test_labels), auc(rules_scores, test_labels)
    current_auc = None
    if current_artifact is not None:
        try:
            current = RiskModel(current_artifact)
            current_auc = auc([current.predict(r["features"])[0] for r in test_rows], test_labels)
        except Exception:
            current_auc = None

    gains = booster.feature_importance(importance_type="gain")
    top = sorted(zip(feature_names, gains), key=lambda item: item[1], reverse=True)[:15]
    report.update({
        "splits": {"train": len(train_rows), "calibration": len(cal_rows), "test": len(test_rows)},
        "test_period": {"from": test_rows[0]["created_at"].isoformat(), "to": test_rows[-1]["created_at"].isoformat()},
        "test_bad_orders": sum(test_labels),
        "trees": len(dump["tree_info"]),
        "ml_auc": round(ml_auc, 4) if ml_auc is not None else None,
        "rules_auc": round(rules_auc, 4) if rules_auc is not None else None,
        # The active model, scored on this same test period (fair comparison).
        "active_model_auc_same_test": round(current_auc, 4) if current_auc is not None else None,
        "rules_flag_rate": round(rules_flag_rate, 4),
        # Same number of orders flagged as the rules flag today.
        "at_rules_flag_rate": {
            "rules": at_flag_rate(rules_scores, test_labels, rules_flag_rate),
            "ml": at_flag_rate(ml_scores, test_labels, rules_flag_rate),
        },
        "top_features": [{"feature": f, "gain": round(float(g), 2)} for f, g in top if g > 0],
    })
    ready = (
        sum(test_labels) >= MIN_TEST_POSITIVES
        and ml_auc is not None and ml_auc >= MIN_AUC
        and (rules_auc is None or ml_auc > rules_auc)
    )
    report["ready"] = bool(ready)
    if not ready:
        report["reason"] = "below_required_level"
    return (artifact, report, booster) if return_booster else (artifact, report)


def save_version(db: Session, artifact: dict, report: dict, *, activate_if_ready: bool) -> RiskModelVersion:
    version = RiskModelVersion(
        status="candidate", feature_schema_version=FEATURE_SCHEMA_VERSION, model=artifact, report=report,
        trained_on=int(report["labelled_orders"]),
    )
    db.add(version)
    db.flush()
    if activate_if_ready and report.get("ready"):
        current_auc = report.get("active_model_auc_same_test")
        if current_auc is None or report["ml_auc"] >= current_auc:
            activate(db, version)
    return version


class ActivationRefused(ValueError):
    pass


def activate(db: Session, version: RiskModelVersion, *, force: bool = False) -> None:
    """Make ``version`` the model that scores new orders (silently).

    Refuses a version built for another feature schema (it could not score
    anything) and, unless ``force``, one below the required level."""
    if version.feature_schema_version != FEATURE_SCHEMA_VERSION:
        raise ActivationRefused("feature schema mismatch")
    if not force and not (version.report or {}).get("ready"):
        raise ActivationRefused("version is below the required level")
    RiskModel(version.model)  # must load
    actives = db.scalars(
        select(RiskModelVersion).where(RiskModelVersion.status == "active").with_for_update()
    ).all()
    for other in actives:
        other.status = "retired"
    db.flush()  # the partial unique index allows one active row
    version.status = "active"
    version.activated_at = datetime.now(timezone.utc)
    db.flush()
