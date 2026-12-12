import importlib.util
from pathlib import Path

import pytest

from fleetflow_mlops import synthetic


@pytest.fixture(scope="session")
def shifted_series():
    """98 days of SYNTHETIC demand with a regime shift from day 63 (same as ci/scenario.sh)."""
    return synthetic.generate(98, seed=7, shift=synthetic.ShiftSpec(63))


@pytest.fixture(scope="session")
def normal_series(shifted_series):
    return shifted_series[: 56 * 24]


@pytest.fixture(scope="session")
def repo_baselines():
    """The existing ml/evaluation/demand_baselines.py, loaded by path."""
    path = Path(__file__).resolve().parents[2] / "evaluation" / "demand_baselines.py"
    spec = importlib.util.spec_from_file_location("demand_baselines", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
