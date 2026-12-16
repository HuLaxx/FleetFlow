"""Promotion gate: a challenger becomes champion only if every check passes.

The checks follow ``ml/EVALUATION_V2.md`` ("reject models that do not beat
the baseline") plus the usual champion/challenger rule: a challenger must
beat the current champion *on the same holdout* by a margin, so the registry
does not churn on noise.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class GatePolicy:
    min_improvement_vs_best_baseline: float = 0.05  # MAE at least 5% below the best baseline
    min_improvement_vs_champion: float = 0.02  # and 2% below the champion on the same holdout
    max_abs_bias_pct: float = 10.0  # |sum(pred - actual)| / sum(actual)
    max_p99_latency_ms: float = 50.0  # single request, feature build + predict
    min_holdout_hours: int = 168


@dataclass
class GateCheck:
    name: str
    passed: bool
    observed: float | None
    threshold: float | None
    detail: str


@dataclass
class GateDecision:
    promote: bool
    checks: list[GateCheck] = field(default_factory=list)

    @property
    def failed(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]

    def to_dict(self) -> dict:
        return {"promote": self.promote, "failed": self.failed, "checks": [asdict(c) for c in self.checks]}


def decide(
    candidate: dict,
    baselines: dict[str, dict],
    champion: dict | None,
    latency: dict,
    *,
    predictions_valid: bool,
    policy: GatePolicy | None = None,
) -> GateDecision:
    """Apply ``policy`` to holdout metrics (dicts as produced by ``modeling.score``)."""
    policy = policy or GatePolicy()
    checks: list[GateCheck] = []

    checks.append(
        GateCheck(
            "predictions_valid",
            predictions_valid,
            None,
            None,
            "all holdout predictions finite and non-negative" if predictions_valid else "NaN/inf/negative predictions",
        )
    )
    checks.append(
        GateCheck(
            "holdout_size",
            candidate["n"] >= policy.min_holdout_hours,
            float(candidate["n"]),
            float(policy.min_holdout_hours),
            "holdout hours scored",
        )
    )

    best_name = min(baselines, key=lambda k: baselines[k]["mae"])
    best = baselines[best_name]["mae"]
    limit = best * (1 - policy.min_improvement_vs_best_baseline)
    checks.append(
        GateCheck(
            "beats_best_baseline",
            candidate["mae"] <= limit,
            candidate["mae"],
            round(limit, 6),
            f"MAE vs best baseline {best_name} ({best:.4f}) minus {policy.min_improvement_vs_best_baseline:.0%}",
        )
    )

    if champion is None:
        checks.append(GateCheck("beats_champion", True, candidate["mae"], None, "no champion yet: first promotion"))
    else:
        limit = champion["mae"] * (1 - policy.min_improvement_vs_champion)
        checks.append(
            GateCheck(
                "beats_champion",
                candidate["mae"] <= limit,
                candidate["mae"],
                round(limit, 6),
                f"MAE vs champion v{champion.get('version', '?')} ({champion['mae']:.4f}) on the same holdout "
                f"minus {policy.min_improvement_vs_champion:.0%}",
            )
        )

    bias = candidate.get("bias_pct", float("nan"))
    checks.append(
        GateCheck(
            "bias_within_limit",
            not math.isnan(bias) and abs(bias) <= policy.max_abs_bias_pct,
            bias,
            policy.max_abs_bias_pct,
            "absolute total bias, % of actual demand",
        )
    )
    checks.append(
        GateCheck(
            "latency_p99_within_budget",
            latency["p99_ms"] <= policy.max_p99_latency_ms,
            latency["p99_ms"],
            policy.max_p99_latency_ms,
            "single-request p99 latency in ms (feature build + predict)",
        )
    )
    return GateDecision(promote=all(c.passed for c in checks), checks=checks)
