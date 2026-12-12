import os

import numpy as np
import pytest
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression

from fleetflow_mlops.registry import CHAMPION, PREVIOUS, LocalRegistry, MlflowRegistry, open_registry

REQUIRE_MLFLOW = os.environ.get("FLEETFLOW_REQUIRE_MLFLOW") == "1"


def _mlflow_available():
    try:
        import mlflow  # noqa: F401
    except ImportError:
        if REQUIRE_MLFLOW:
            raise
        return False
    return True


@pytest.fixture(params=["local", "mlflow"])
def registry(request, tmp_path, monkeypatch):
    if request.param == "local":
        return LocalRegistry(tmp_path / "reg", "demand")
    if not _mlflow_available():
        pytest.skip("mlflow not installed (CI sets FLEETFLOW_REQUIRE_MLFLOW=1 so this cannot skip there)")
    monkeypatch.setenv("FLEETFLOW_MLFLOW_ARTIFACTS", str(tmp_path / "artifacts"))
    return MlflowRegistry(f"sqlite:///{tmp_path / 'mlflow.db'}", "demand")


def _model(slope):
    X = np.arange(10, dtype=float).reshape(-1, 1)
    return LinearRegression().fit(X, slope * X.ravel())


def _register(reg, slope, mae):
    return reg.register(
        _model(slope),
        params={"model_kind": "linear"},
        metrics={"holdout_mae": mae},
        tags={"model_kind": "linear", "gate": "passed"},
        profile={"columns": {}, "slope": slope},
        report={"note": "test"},
    )


def test_champion_lifecycle(registry):
    assert registry.champion() is None and registry.alias(CHAMPION) is None
    v1 = _register(registry, 2.0, 1.5)
    assert registry.champion() is None  # registering does not promote
    registry.promote(v1)
    champ = registry.champion()
    assert champ.version == v1 and champ.metrics["holdout_mae"] == pytest.approx(1.5)
    assert champ.profile["slope"] == 2.0
    assert champ.model.predict([[3.0]])[0] == pytest.approx(6.0)

    v2 = _register(registry, 3.0, 1.2)
    assert int(v2) == int(v1) + 1
    registry.set_tags(v2, {"gate": "rejected"})
    assert registry.alias(CHAMPION) == v1  # a rejected version never takes the alias

    v3 = _register(registry, 4.0, 1.0)
    registry.promote(v3)
    assert registry.alias(CHAMPION) == v3 and registry.alias(PREVIOUS) == v1
    assert registry.champion().model.predict([[1.0]])[0] == pytest.approx(4.0)
    tags = {v["version"]: v["tags"] for v in registry.versions()}
    assert tags[v2]["gate"] == "rejected" and set(tags) == {v1, v2, v3}


def test_gradient_boosting_roundtrip(registry):
    """The production model kind survives register -> promote -> load with identical predictions.

    MLflow 3 serialises scikit-learn models with skops, which rejects
    HistGradientBoosting tree nodes unless they are explicitly trusted.
    """
    rng = np.random.default_rng(0)
    X = rng.normal(size=(300, 4))
    y = np.exp(0.3 * X[:, 0]) + 1
    model = HistGradientBoostingRegressor(loss="poisson", max_iter=30, random_state=0).fit(X, y)
    version = registry.register(
        model, params={}, metrics={"holdout_mae": 0.1}, tags={"model_kind": "gbm"}, profile={}, report={}
    )
    registry.promote(version)
    np.testing.assert_allclose(registry.champion().model.predict(X), model.predict(X))


def test_local_promote_unknown_version(tmp_path):
    reg = LocalRegistry(tmp_path, "m")
    with pytest.raises(KeyError):
        reg.promote("9")


def test_open_registry_dispatch(tmp_path):
    assert isinstance(open_registry(str(tmp_path), "m"), LocalRegistry)
    assert isinstance(open_registry(f"file:{tmp_path}", "m"), LocalRegistry)
