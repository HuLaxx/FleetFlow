"""Summarise a re-plan (``terraform show -json PLAN``) as the resources and attributes it would change.

Usage: terraform show -json replan.tfplan | python plan_drift.py drift.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def changed_attributes(before: dict | None, after: dict | None, unknown: dict | None) -> list[str]:
    before, after, unknown = before or {}, after or {}, unknown or {}
    keys = set(before) | set(after) | set(unknown)
    return sorted(k for k in keys if unknown.get(k) is True or before.get(k) != after.get(k))


def summarise(plan: dict) -> list[dict]:
    out = []
    for rc in plan.get("resource_changes", []):
        actions = rc["change"]["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        change = rc["change"]
        out.append(
            {
                "address": rc["address"],
                "actions": actions,
                "attributes": changed_attributes(
                    change.get("before"), change.get("after"), change.get("after_unknown")
                ),
            }
        )
    return out


if __name__ == "__main__":
    drift = summarise(json.load(sys.stdin))
    Path(sys.argv[1]).write_text(json.dumps(drift, indent=2) + "\n")
    for d in drift:
        print(f"{d['address']}: {'/'.join(d['actions'])} {', '.join(d['attributes'])}")
