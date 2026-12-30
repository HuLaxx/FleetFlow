"""Precision / recall / F1 against the injected labels, threshold sweeps, and the CI gate.

An alert is a true positive when (vehicle, type, anchor event) matches a label.
Every number this module produces is about SYNTHETIC data with injected
anomalies: it shows the detectors find what the generator planted, at the
stated thresholds, and how the trade-off moves. It is not a field accuracy.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .detectors import ANOMALY_TYPES, GPS_TELEPORT, SIGNAL_LOST, SPEED_SPIKE, Alert, DetectorConfig
from .reference import LogRecord, run_reference
from .synthetic import Label


@dataclass(frozen=True)
class Score:
    anomaly_type: str
    tp: int
    fp: int
    fn: int

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 1.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def as_dict(self) -> dict:
        return {"type": self.anomaly_type, "tp": self.tp, "fp": self.fp, "fn": self.fn,
                "precision": round(self.precision, 4), "recall": round(self.recall, 4), "f1": round(self.f1, 4)}


def score(alerts: Iterable[Alert], labels: Iterable[Label]) -> dict[str, Score]:
    found = {(a.vehicle_id, a.anomaly_type, a.anchor_event_id) for a in alerts}
    truth = {lb.key() for lb in labels}
    out = {}
    for kind in ANOMALY_TYPES:
        f = {k for k in found if k[1] == kind}
        t = {k for k in truth if k[1] == kind}
        out[kind] = Score(kind, len(f & t), len(f - t), len(t - f))
    return out


def missed(alerts: Iterable[Alert], labels: Iterable[Label]) -> list[dict]:
    found = {(a.vehicle_id, a.anomaly_type, a.anchor_event_id) for a in alerts}
    return [{"type": lb.anomaly_type, "magnitude": lb.magnitude} for lb in labels if lb.key() not in found]


SWEEPS = {
    GPS_TELEPORT: ("teleport_kmh", [150.0, 200.0, 250.0, 300.0, 400.0]),
    SPEED_SPIKE: ("spike_min_kmh", [80.0, 90.0, 100.0, 110.0, 120.0]),
    SIGNAL_LOST: ("signal_lost_s", [180.0, 240.0, 300.0, 420.0, 600.0]),
}


def sweep(log: list[LogRecord], labels: list[Label], cfg: DetectorConfig | None = None) -> dict[str, list[dict]]:
    """Vary one threshold per anomaly type (others at default) and score each setting."""
    cfg = cfg or DetectorConfig()
    out: dict[str, list[dict]] = {}
    for kind, (param, values) in SWEEPS.items():
        rows = []
        for value in values:
            result = run_reference(log, cfg.replace(**{param: value}))
            s = score(result.alerts, labels)[kind].as_dict()
            rows.append({param: value, **s, "default": value == getattr(cfg, param)})
        out[kind] = rows
    # The track cross-check margin of the spike detector (0 disables it in effect).
    rows = []
    for margin in [-1000.0, 20.0, 40.0, 60.0, 80.0]:
        s = score(run_reference(log, cfg.replace(spike_margin_kmh=margin)).alerts, labels)[SPEED_SPIKE].as_dict()
        rows.append({"spike_margin_kmh": margin, **s, "default": margin == cfg.spike_margin_kmh})
    out["speed_spike_margin"] = rows
    return out


def load_gate(path: str | Path) -> dict:
    return json.loads(Path(path).read_text())


def check_gate(scores: dict[str, Score], gate: dict) -> list[str]:
    """Return gate failures (empty list = pass)."""
    failures = []
    for kind, s in scores.items():
        for metric in ("precision", "recall", "f1"):
            floor = gate.get(f"min_{metric}", {}).get(kind)
            if floor is not None and getattr(s, metric) < floor:
                failures.append(f"{kind} {metric} {getattr(s, metric):.4f} < {floor}")
    return failures
