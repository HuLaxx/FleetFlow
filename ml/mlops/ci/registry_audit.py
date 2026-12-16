"""Print (and check) the MLflow registry state left by ci/scenario.sh.

Usage: python registry_audit.py TRACKING_URI MODEL_NAME OUT_MD
Asserts: versions 1-3 exist, v2 is tagged gate=rejected, champion -> 3,
previous_champion -> 1. Writes a Markdown table for the PR comment.
"""

import sys

from mlflow.tracking import MlflowClient


def main() -> int:
    uri, name, out = sys.argv[1], sys.argv[2], sys.argv[3]
    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    versions = sorted(client.search_model_versions(f"name='{name}'"), key=lambda v: int(v.version))
    aliases = {}
    for alias in ("champion", "previous_champion"):
        aliases[alias] = str(client.get_model_version_by_alias(name, alias).version)  # int in MLflow 3
    lines = [
        f"MLflow registered model `{name}`: champion -> v{aliases['champion']}, "
        f"previous_champion -> v{aliases['previous_champion']}",
        "",
        "| Version | Kind | Gate | Holdout MAE | Best baseline MAE | p99 ms |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    for v in versions:
        run = client.get_run(v.tags["run_id"])
        m = run.data.metrics
        lines.append(
            f"| v{v.version} | {v.tags.get('model_kind')} | {v.tags.get('gate')} | {m['holdout_mae']:.3f} | "
            f"{m['best_baseline_mae']:.3f} | {m['latency_p99_ms']:.3f} |"
        )
    text = "\n".join(lines) + "\n"
    open(out, "w", encoding="utf-8").write(text)
    print(text)
    gates = {str(v.version): v.tags.get("gate") for v in versions}
    problems = []
    if sorted(gates, key=int) != ["1", "2", "3"]:
        problems.append(f"expected versions 1-3, got {sorted(gates)}")
    if gates.get("2") != "rejected" or gates.get("1") != "passed" or gates.get("3") != "passed":
        problems.append(f"unexpected gate tags {gates}")
    if aliases != {"champion": "3", "previous_champion": "1"}:
        problems.append(f"unexpected aliases {aliases}")
    for p in problems:
        print("AUDIT FAILED: " + p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
