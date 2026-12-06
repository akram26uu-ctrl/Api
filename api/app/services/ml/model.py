"""Pure-Python evaluation of a trained LightGBM model.

The API image does not ship numpy/LightGBM: training runs in its own
container and stores ``Booster.dump_model()`` JSON. Walking those trees here
gives the same raw score as ``Booster.predict`` (checked by a parity test in
the training container) in well under a millisecond per order.
"""
from __future__ import annotations

import bisect
import math
from functools import cached_property

from app.services.ml.features import CATEGORICAL_FEATURES

NAN = float("nan")


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def _go_left(node: dict, value: float, categories: dict[int, frozenset[int]]) -> bool:
    missing = node.get("missing_type", "None")
    if node["decision_type"] == "==":
        # LightGBM >= 3: NaN (and negative codes) always go right in a
        # categorical split, whatever missing_type says.
        if math.isnan(value):
            return False
        as_int = int(value)
        if as_int < 0:
            return False
        return as_int in categories[id(node)]
    if math.isnan(value) and missing != "NaN":
        value = 0.0
    if (missing == "Zero" and abs(value) <= 1e-35) or (missing == "NaN" and math.isnan(value)):
        return bool(node["default_left"])
    return value <= node["threshold"]


def _categorical_sets(root: dict) -> dict[int, frozenset[int]]:
    """Parsed categorical thresholds ("1||4||7"), keyed by node identity.
    Kept outside the artifact so the stored JSON is never modified."""
    found: dict[int, frozenset[int]] = {}
    stack = [root]
    while stack:
        current = stack.pop()
        if "leaf_value" in current or "decision_type" not in current:
            continue
        if current["decision_type"] == "==":
            found[id(current)] = frozenset(int(v) for v in str(current["threshold"]).split("||") if v != "")
        stack.extend((current["left_child"], current["right_child"]))
    return found


class RiskModel:
    """A stored model artifact: {"feature_names", "categorical", "lgb", "calibration"}."""

    def __init__(self, artifact: dict):
        self.artifact = artifact
        self.feature_names: list[str] = list(artifact["feature_names"])
        self.vocab: dict[str, dict[str, int]] = artifact.get("categorical", {})
        self.trees = [info["tree_structure"] for info in artifact["lgb"]["tree_info"]]
        self.categories: dict[int, frozenset[int]] = {}
        for tree in self.trees:
            self.categories.update(_categorical_sets(tree))
        calibration = artifact.get("calibration") or {}
        self.cal_x: list[float] = list(calibration.get("x") or [])
        self.cal_y: list[float] = list(calibration.get("y") or [])

    @cached_property
    def index(self) -> dict[str, int]:
        return {name: i for i, name in enumerate(self.feature_names)}

    def vector(self, features: dict) -> list[float]:
        row = []
        for name in self.feature_names:
            value = features.get(name)
            if name in CATEGORICAL_FEATURES or name in self.vocab:
                code = self.vocab.get(name, {}).get(str(value)) if value is not None else None
                row.append(float(code) if code is not None else NAN)
            elif value is None:
                row.append(NAN)
            else:
                row.append(float(value))
        return row

    def raw_score(self, row: list[float], contributions: list[float] | None = None) -> float:
        total = 0.0
        for tree in self.trees:
            node = tree
            if "leaf_value" in node:  # a tree with a single leaf
                total += node["leaf_value"]
                continue
            while "leaf_value" not in node:
                feature = node["split_feature"]
                child = node["left_child"] if _go_left(node, row[feature], self.categories) else node["right_child"]
                if contributions is not None:
                    before = node["internal_value"]
                    after = child["leaf_value"] if "leaf_value" in child else child["internal_value"]
                    contributions[feature] += after - before
                node = child
            total += node["leaf_value"]
        return total

    def calibrate(self, probability: float) -> float:
        if not self.cal_x:
            return probability
        if probability <= self.cal_x[0]:
            return self.cal_y[0]
        if probability >= self.cal_x[-1]:
            return self.cal_y[-1]
        i = bisect.bisect_right(self.cal_x, probability)
        x0, x1, y0, y1 = self.cal_x[i - 1], self.cal_x[i], self.cal_y[i - 1], self.cal_y[i]
        return y0 if x1 == x0 else y0 + (y1 - y0) * (probability - x0) / (x1 - x0)

    def predict(self, features: dict, top: int = 5) -> tuple[float, list[dict]]:
        """(calibrated probability of a bad outcome, top contributing features)."""
        row = self.vector(features)
        contributions = [0.0] * len(row)
        probability = self.calibrate(_sigmoid(self.raw_score(row, contributions)))
        ranked = sorted(range(len(row)), key=lambda i: abs(contributions[i]), reverse=True)
        drivers = [
            {"feature": self.feature_names[i], "contribution": round(contributions[i], 4),
             "value": features.get(self.feature_names[i])}
            for i in ranked[:top] if contributions[i] != 0
        ]
        return probability, drivers


# ---------------------------------------------------------------------------
# Metrics and calibration helpers (pure Python, used by training and reports)
# ---------------------------------------------------------------------------

def auc(scores: list[float], labels: list[int]) -> float | None:
    """ROC AUC (Mann-Whitney, ties counted half). None without both classes."""
    positives = sum(labels)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        average_rank = (i + j) / 2 + 1
        rank_sum += average_rank * sum(labels[order[k]] for k in range(i, j + 1))
        i = j + 1
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def isotonic_points(scores: list[float], labels: list[int]) -> dict[str, list[float]]:
    """Pool-adjacent-violators fit; returns breakpoints for ``RiskModel.calibrate``."""
    grouped: dict[float, list[float]] = {}
    for x, y in zip(scores, labels):  # equal scores form one block
        entry = grouped.setdefault(x, [0.0, 0.0])
        entry[0] += float(y)
        entry[1] += 1.0
    blocks: list[list[float]] = []  # [sum_y, weight, min_x, max_x]
    for x in sorted(grouped):
        blocks.append([grouped[x][0], grouped[x][1], x, x])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            y2, w2, _, hi = blocks.pop()
            blocks[-1][0] += y2
            blocks[-1][1] += w2
            blocks[-1][3] = hi
    xs, ys = [], []
    for total, weight, lo, hi in blocks:
        value = total / weight
        xs.extend((lo, hi))
        ys.extend((value, value))
    return {"x": xs, "y": ys}


def at_flag_rate(scores: list[float], labels: list[int], rate: float) -> dict:
    """Precision/recall when the top ``rate`` share of orders is flagged."""
    if not scores:
        return {"flagged": 0, "precision": None, "recall": None}
    count = max(1, round(len(scores) * rate))
    ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:count]
    caught = sum(labels[i] for i in ranked)
    positives = sum(labels)
    return {
        "flagged": count,
        "precision": round(caught / count, 4),
        "recall": round(caught / positives, 4) if positives else None,
    }
