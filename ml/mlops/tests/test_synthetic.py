import json

import pytest

from fleetflow_mlops import synthetic


def test_deterministic_and_prefix_stable():
    short = synthetic.generate(20, seed=3)
    long = synthetic.generate(30, seed=3)
    assert short == long[: len(short)]
    assert synthetic.generate(20, seed=3) == short
    assert synthetic.generate(20, seed=4) != short


def test_shift_raises_demand_only_after_it_starts():
    shift = synthetic.ShiftSpec(from_day=10, level=1.5, late_peak=10)
    before = sum(synthetic.expected_rate(i, shift) for i in range(9 * 24, 10 * 24))
    plain_after = sum(synthetic.expected_rate(i) for i in range(10 * 24, 11 * 24))
    shifted_after = sum(synthetic.expected_rate(i, shift) for i in range(10 * 24, 11 * 24))
    assert before == pytest.approx(sum(synthetic.expected_rate(i) for i in range(9 * 24, 10 * 24)))
    assert shifted_after == pytest.approx(plain_after * 1.5 + 4 * 10)


def test_too_short_rejected():
    with pytest.raises(ValueError):
        synthetic.generate(8)


def test_roundtrip_and_compatible_with_repo_baseline_loader(tmp_path, repo_baselines):
    rows = synthetic.generate(10, seed=1)
    path = synthetic.write_jsonl(rows, tmp_path / "d.jsonl")
    assert synthetic.read_jsonl(path) == rows
    # The existing ml/evaluation/demand_baselines.py accepts the same file.
    loaded = repo_baselines.load_counts(path)
    assert [c for _, c in loaded] == [c for _, c in rows]


@pytest.mark.parametrize(
    "rows, message",
    [
        ([{"hour_utc": "2026-06-01T00:00:00+00:00", "order_count": 1, "x": 1}], "exactly"),
        ([{"hour_utc": "2026-06-01T00:00:00", "order_count": 1}], "UTC"),
        ([{"hour_utc": "2026-06-01T00:00:00+00:00", "order_count": -1}], "non-negative"),
        (
            [
                {"hour_utc": "2026-06-01T00:00:00+00:00", "order_count": 1},
                {"hour_utc": "2026-06-01T02:00:00+00:00", "order_count": 1},
            ],
            "consecutive",
        ),
    ],
)
def test_read_rejects_bad_rows(tmp_path, rows, message):
    path = tmp_path / "bad.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match=message):
        synthetic.read_jsonl(path)


def test_read_rejects_empty(tmp_path):
    path = tmp_path / "empty.jsonl"
    path.write_text("\n")
    with pytest.raises(ValueError, match="no rows"):
        synthetic.read_jsonl(path)
