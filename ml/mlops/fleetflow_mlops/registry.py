"""Model registry with a ``champion`` alias: MLflow, or a local directory.

``MlflowRegistry`` is the real one: every candidate is logged as an MLflow run
(params, metrics, the fitted model, the drift reference profile and the gate
report) and registered as a new model version. The ``champion`` alias moves
only when the gate passes; rejected versions stay in the registry with
``gate=rejected`` so the decision is auditable.

``LocalRegistry`` has the same interface on a plain directory so the unit
tests and a laptop run need no MLflow install. The model files it writes are
pickles (joblib): only load registries you created yourself.
"""

from __future__ import annotations

import inspect
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

CHAMPION = "champion"
PREVIOUS = "previous_champion"
# MLflow >= 3.x saves scikit-learn models with skops and refuses types it cannot
# vet. HistGradientBoosting's tree nodes are such a type: they are only unsafe
# in files from an untrusted source, and this registry only loads models it
# trained itself, so this one reviewed type is allowed explicitly.
SKOPS_TRUSTED_TYPES = ["sklearn.ensemble._hist_gradient_boosting.predictor.TreePredictor"]


def _skops_kwargs(fn) -> dict:
    accepted = inspect.signature(fn).parameters
    return {"skops_trusted_types": SKOPS_TRUSTED_TYPES} if "skops_trusted_types" in accepted else {}


@dataclass
class ModelVersion:
    name: str
    version: str
    metrics: dict[str, float]
    tags: dict[str, str]
    profile: dict
    model: Any = field(default=None, repr=False)


class Registry(Protocol):
    name: str

    def register(self, model, *, params: dict, metrics: dict, tags: dict, profile: dict, report: dict) -> str: ...
    def set_tags(self, version: str, tags: dict[str, str]) -> None: ...
    def promote(self, version: str) -> None: ...
    def alias(self, alias: str) -> str | None: ...
    def champion(self) -> ModelVersion | None: ...


def _atomic_json(path: Path, data: Any) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True, default=str)
    os.replace(tmp, path)


class LocalRegistry:
    """Directory layout: ``<root>/<name>/versions/<n>/{model.joblib,meta.json}`` + ``aliases.json``."""

    def __init__(self, root: str | os.PathLike[str], name: str):
        self.name = name
        self.base = Path(root) / name
        (self.base / "versions").mkdir(parents=True, exist_ok=True)

    def _aliases(self) -> dict[str, str]:
        path = self.base / "aliases.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def _meta_path(self, version: str) -> Path:
        return self.base / "versions" / str(version) / "meta.json"

    def register(self, model, *, params, metrics, tags, profile, report) -> str:
        import joblib

        existing = [int(p.name) for p in (self.base / "versions").iterdir() if p.name.isdigit()]
        version = max(existing, default=0) + 1
        vdir = self.base / "versions" / str(version)
        vdir.mkdir()  # fails if a concurrent writer took the number
        joblib.dump(model, vdir / "model.joblib")
        meta = {
            "version": str(version),
            "created_at": datetime.now(UTC).isoformat(),
            "params": params,
            "metrics": metrics,
            "tags": {k: str(v) for k, v in tags.items()},
            "profile": profile,
            "report": report,
        }
        _atomic_json(vdir / "meta.json", meta)
        return str(version)

    def set_tags(self, version, tags) -> None:
        path = self._meta_path(version)
        meta = json.loads(path.read_text())
        meta["tags"].update({k: str(v) for k, v in tags.items()})
        _atomic_json(path, meta)

    def promote(self, version) -> None:
        if not self._meta_path(version).exists():
            raise KeyError(f"{self.name} has no version {version}")
        aliases = self._aliases()
        if aliases.get(CHAMPION) and aliases[CHAMPION] != str(version):
            aliases[PREVIOUS] = aliases[CHAMPION]
        aliases[CHAMPION] = str(version)
        _atomic_json(self.base / "aliases.json", aliases)

    def alias(self, alias) -> str | None:
        return self._aliases().get(alias)

    def champion(self) -> ModelVersion | None:
        import joblib

        version = self.alias(CHAMPION)
        if version is None:
            return None
        meta = json.loads(self._meta_path(version).read_text())
        model = joblib.load(self.base / "versions" / version / "model.joblib")
        return ModelVersion(self.name, version, meta["metrics"], meta["tags"], meta["profile"], model)

    def versions(self) -> list[dict]:
        out = []
        for p in sorted((self.base / "versions").iterdir(), key=lambda p: int(p.name) if p.name.isdigit() else -1):
            if p.name.isdigit():
                meta = json.loads((p / "meta.json").read_text())
                out.append({"version": meta["version"], "tags": meta["tags"], "metrics": meta["metrics"]})
        return out


class MlflowRegistry:
    """MLflow tracking + model registry (any backend that supports the registry, e.g. ``sqlite:///mlflow.db``)."""

    def __init__(self, tracking_uri: str, name: str, experiment: str = "fleetflow-demand-forecast"):
        import mlflow
        from mlflow.tracking import MlflowClient

        self.name = name
        self._mlflow = mlflow
        mlflow.set_tracking_uri(tracking_uri)
        mlflow.set_registry_uri(tracking_uri)
        if mlflow.get_experiment_by_name(experiment) is None:
            artifact_root = os.environ.get("FLEETFLOW_MLFLOW_ARTIFACTS")
            kwargs = {"artifact_location": Path(artifact_root).resolve().as_uri()} if artifact_root else {}
            mlflow.create_experiment(experiment, **kwargs)
        mlflow.set_experiment(experiment)
        self.client = MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)

    def register(self, model, *, params, metrics, tags, profile, report) -> str:
        import mlflow.sklearn

        mlflow = self._mlflow
        with mlflow.start_run(run_name=f"{self.name}-{tags.get('model_kind', 'model')}") as run:
            mlflow.log_params(params)
            mlflow.log_metrics({k: float(v) for k, v in metrics.items()})
            mlflow.set_tags({k: str(v) for k, v in tags.items()})
            mlflow.log_dict(profile, "reference_profile.json")
            mlflow.log_dict(report, "gate_report.json")
            # MLflow 3 renamed artifact_path to name; support both.
            key = "name" if "name" in inspect.signature(mlflow.sklearn.log_model).parameters else "artifact_path"
            info = mlflow.sklearn.log_model(model, **{key: "model"}, **_skops_kwargs(mlflow.sklearn.log_model))
            run_id = run.info.run_id
        mv = mlflow.register_model(info.model_uri, self.name, tags={k: str(v) for k, v in tags.items()})
        self.client.set_model_version_tag(self.name, mv.version, "run_id", run_id)
        return str(mv.version)

    def set_tags(self, version, tags) -> None:
        for key, value in tags.items():
            self.client.set_model_version_tag(self.name, str(version), key, str(value))

    def promote(self, version) -> None:
        current = self.alias(CHAMPION)
        if current and current != str(version):
            self.client.set_registered_model_alias(self.name, PREVIOUS, current)
        self.client.set_registered_model_alias(self.name, CHAMPION, str(version))

    def alias(self, alias) -> str | None:
        from mlflow.exceptions import MlflowException

        try:
            return str(self.client.get_model_version_by_alias(self.name, alias).version)
        except MlflowException:
            return None

    def champion(self) -> ModelVersion | None:
        import mlflow.artifacts
        import mlflow.sklearn
        from mlflow.exceptions import MlflowException

        try:
            mv = self.client.get_model_version_by_alias(self.name, CHAMPION)
        except MlflowException:
            return None
        run_id = mv.tags.get("run_id") or mv.run_id
        metrics = dict(self.client.get_run(run_id).data.metrics)
        profile = mlflow.artifacts.load_dict(f"runs:/{run_id}/reference_profile.json")
        load = mlflow.sklearn.load_model
        model = load(f"models:/{self.name}@{CHAMPION}", **_skops_kwargs(load))
        return ModelVersion(self.name, str(mv.version), metrics, dict(mv.tags), profile, model)

    def versions(self) -> list[dict]:
        out = []
        for mv in self.client.search_model_versions(f"name='{self.name}'"):
            out.append({"version": str(mv.version), "tags": dict(mv.tags), "metrics": {}})
        return sorted(out, key=lambda v: int(v["version"]))


def open_registry(uri: str, name: str) -> LocalRegistry | MlflowRegistry:
    """``sqlite:///...``, ``postgresql://...``, ``http(s)://...`` -> MLflow; ``file:...`` or a path -> local."""
    if uri.startswith(("sqlite:", "postgresql", "mysql", "http://", "https://", "databricks")):
        return MlflowRegistry(uri, name)
    return LocalRegistry(uri.removeprefix("file:"), name)
