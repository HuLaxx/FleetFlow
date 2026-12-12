import pytest

from fleetflow_mlops.gate import GatePolicy, decide

BASELINES = {
    "last_hour": {"mae": 5.0},
    "same_hour_last_week": {"mae": 4.0},
}
FAST = {"p99_ms": 3.0}


def cand(mae, n=168, bias=-2.0):
    return {"mae": mae, "n": n, "bias_pct": bias}


def test_first_candidate_that_beats_baseline_is_promoted():
    d = decide(cand(3.5), BASELINES, None, FAST, predictions_valid=True)
    assert d.promote and d.failed == []
    names = [c.name for c in d.checks]
    assert names == [
        "predictions_valid", "holdout_size", "beats_best_baseline", "beats_champion",
        "bias_within_limit", "latency_p99_within_budget",
    ]  # fmt: skip


def test_margin_vs_best_baseline_is_enforced():
    # best baseline 4.0, 5% margin -> must be <= 3.8
    assert decide(cand(3.8), BASELINES, None, FAST, predictions_valid=True).promote
    d = decide(cand(3.81), BASELINES, None, FAST, predictions_valid=True)
    assert not d.promote and d.failed == ["beats_best_baseline"]


def test_challenger_must_beat_champion_on_same_holdout():
    champion = {"mae": 3.0, "version": "1"}
    d = decide(cand(2.99), BASELINES, champion, FAST, predictions_valid=True)
    assert not d.promote and d.failed == ["beats_champion"]  # needs <= 2.94
    assert decide(cand(2.94), BASELINES, champion, FAST, predictions_valid=True).promote


@pytest.mark.parametrize(
    "kwargs, failed",
    [
        ({"candidate": cand(3.0, bias=12.0)}, "bias_within_limit"),
        ({"candidate": cand(3.0, bias=float("nan"))}, "bias_within_limit"),
        ({"latency": {"p99_ms": 51.0}}, "latency_p99_within_budget"),
        ({"valid": False}, "predictions_valid"),
        ({"candidate": cand(3.0, n=100)}, "holdout_size"),
    ],
)
def test_each_check_can_block(kwargs, failed):
    d = decide(
        kwargs.get("candidate", cand(3.0)),
        BASELINES,
        None,
        kwargs.get("latency", FAST),
        predictions_valid=kwargs.get("valid", True),
    )
    assert not d.promote and d.failed == [failed]


def test_policy_is_configurable_and_serialisable():
    policy = GatePolicy(min_improvement_vs_best_baseline=0.0, max_p99_latency_ms=1.0)
    d = decide(cand(4.0), BASELINES, None, {"p99_ms": 2.0}, predictions_valid=True, policy=policy)
    out = d.to_dict()
    assert out["promote"] is False and out["failed"] == ["latency_p99_within_budget"]
    assert {c["name"] for c in out["checks"]} >= {"beats_best_baseline"}
