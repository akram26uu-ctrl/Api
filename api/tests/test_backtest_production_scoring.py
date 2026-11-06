"""Backtest replays must score exactly like production."""
from app.models.enums import RiskEventType
from app.models.risk_event import RiskEvent
from app.services.risk_evaluation_service import RiskEvaluationService
from app.services.risk_service import RiskService


def _production(events: dict[str, int], max_score: int) -> int:
    """What assess_order does with a list of RiskEvent rows."""
    rows = [RiskEvent(event_type=RiskEventType(k), score_impact=v) for k, v in events.items()]
    score, _ = RiskService._apply_group_caps(rows)
    return max(0, min(score, max_score))


CASES = [
    # Network group stacks beyond its cap.
    ({"vpn_detected": 30, "proxy_detected": 25, "tor_detected": 30}, 100),
    # Negative trust signal lowers the score.
    ({"vpn_detected": 30, "trusted_customer_history": -20}, 100),
    # Merchant max_score clamp.
    ({"vpn_detected": 35, "phone_reused": 45, "device_reused": 40}, 70),
    # Negative total clamps at zero.
    ({"trusted_customer_history": -40}, 100),
]


def test_score_event_impacts_matches_assess_order_scoring():
    for events, max_score in CASES:
        assert RiskService.score_event_impacts(events, max_score) == _production(events, max_score), events


def test_weight_replay_respects_caps_negative_signals_and_max_score():
    evaluations = [
        {"final_score": _production(e, m), "events": e, "actual_bad": i % 2 == 0}
        for i, (e, m) in enumerate(CASES * 15)
    ]
    result = RiskEvaluationService.replay_calibration(
        evaluations, review_threshold=40, reject_threshold=70, minimum_samples=1, max_score=100,
    )
    assert result["scoring"] == "production"
    # A multiplier of 1.25 on vpn inside a capped network group must not move
    # orders whose network group is already at the cap.
    vpn = next(c for c in result["weight_candidates"] if c["event_type"] == "vpn_detected" and c["multiplier"] == 1.25)
    expected = {"allow": 0, "review": 0, "reject": 0}
    for row in evaluations:
        adjusted = {**row["events"]}
        if "vpn_detected" in adjusted:
            adjusted["vpn_detected"] = round(adjusted["vpn_detected"] * 1.25)
        expected[RiskService.decision_for_score(_production(adjusted, 100), 40, 70)] += 1
    assert vpn["decisions"] == expected
    # Every threshold candidate reports the reject boundary and a full decision split.
    for candidate in result["threshold_candidates"]:
        d = candidate["decisions"]
        assert d["allow"] + d["review"] + d["reject"] == len(evaluations)
        assert candidate["reject_operating_point"]["threshold"] == candidate["reject_threshold"]
    assert result["baseline_reject"]["threshold"] == 70


def test_replay_consistency_flags_rows_whose_events_do_not_reproduce_the_score():
    good = {"final_score": RiskService.score_event_impacts({"vpn_detected": 30}), "events": {"vpn_detected": 30}, "actual_bad": True}
    drifted = {"final_score": 99, "events": {"vpn_detected": 30}, "actual_bad": False}
    result = RiskEvaluationService.replay_calibration([good, drifted], review_threshold=50, reject_threshold=80,
                                                      minimum_samples=1)
    assert result["replay_consistency"] == {"evaluated_orders": 2, "matching_production_score": 1}


def test_negative_trust_signal_is_kept_in_replay_rows():
    """The repository used max(impact, 0) per event type, erasing trust signals."""
    import inspect
    from app.repositories.risk_evaluation_repository import RiskEvaluationRepository

    source = inspect.getsource(RiskEvaluationRepository.score_attribution)
    assert "max(int(score_impact), int(events.get(key, 0)))" not in source
