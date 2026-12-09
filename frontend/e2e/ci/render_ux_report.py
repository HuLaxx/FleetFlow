#!/usr/bin/env python3
"""Render the frontend UX/accessibility CI results as a Markdown PR comment.

Inputs (all optional, so a crashed step still yields a useful comment):
  --playwright  Playwright JSON reporter output
  --axe         JSON lines written by e2e/a11y-audit.spec.ts (last line per page wins)
  --log         full console log of the test step; its tail is included on failure
  --steps       "name=outcome" pairs for the workflow steps (success/failure/skipped)

Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

MARKER = "<!-- fleetflow-frontend-ux-a11y -->"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def load_json(path: str | None):
    if not path or not Path(path).is_file():
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def walk_specs(suite: dict, file: str = ""):
    file = suite.get("file") or file
    for spec in suite.get("specs", []):
        yield file, spec
    for child in suite.get("suites", []):
        yield from walk_specs(child, file)


def summarise_playwright(report: dict | None):
    rows, counts = [], {"passed": 0, "failed": 0, "flaky": 0, "skipped": 0}
    if not report:
        return rows, counts, None
    for suite in report.get("suites", []):
        for file, spec in walk_specs(suite):
            for t in spec.get("tests", []):
                results = t.get("results", [])
                status = t.get("status", "unknown")  # expected | unexpected | flaky | skipped
                outcome = {"expected": "passed", "unexpected": "failed"}.get(status, status)
                counts[outcome] = counts.get(outcome, 0) + 1
                duration = sum(r.get("duration", 0) for r in results) / 1000
                error = ""
                for r in results:
                    for e in r.get("errors", []) or ([r["error"]] if r.get("error") else []):
                        lines = ANSI.sub("", (e or {}).get("message") or "").strip().splitlines()
                        if lines:
                            error = lines[0][:240]
                rows.append((file, spec.get("title", ""), outcome, duration, error))
    stats = report.get("stats", {})
    return rows, counts, stats.get("duration")


def load_axe(path: str | None):
    pages: dict[str, dict] = {}
    if not path or not Path(path).is_file():
        return []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        pages[entry["name"]] = entry
    return list(pages.values())


def tail(path: str | None, lines: int = 80) -> str:
    if not path or not Path(path).is_file():
        return ""
    text = ANSI.sub("", Path(path).read_text(encoding="utf-8", errors="replace")).splitlines()
    return "\n".join(text[-lines:])


def render(args) -> str:
    steps = dict(pair.split("=", 1) for pair in args.steps if "=" in pair)
    failed_steps = [name for name, outcome in steps.items() if outcome == "failure"]
    rows, counts, duration = summarise_playwright(load_json(args.playwright))
    axe = load_axe(args.axe)
    ok = not failed_steps and counts.get("failed", 0) == 0 and rows

    out = [MARKER, f"## Frontend UX and accessibility checks: {'✅ passed' if ok else '❌ failed'}", ""]
    out.append(f"Commit `{args.sha[:7]}` · [workflow run]({args.run_url})")
    out.append("")
    if steps:
        out.append("| Step | Outcome |\n| :--- | :--- |")
        out += [f"| {name} | {outcome} |" for name, outcome in steps.items()]
        out.append("")
    if rows:
        secs = f" in {duration / 1000:.1f} s" if isinstance(duration, (int, float)) else ""
        out.append(
            f"**Playwright:** {counts.get('passed', 0)} passed, {counts.get('failed', 0)} failed, "
            f"{counts.get('flaky', 0)} flaky, {counts.get('skipped', 0)} skipped{secs} "
            "(Chromium against the `next build` standalone server, no FastAPI running; fixtures are synthetic)."
        )
        out.append("")
        out.append("| Spec | Test | Result | Time (s) |\n| :--- | :--- | :--- | ---: |")
        for file, title, outcome, secs_, _ in rows:
            out.append(f"| `{Path(file).name}` | {title} | {outcome} | {secs_:.1f} |")
        out.append("")
        errors = [(title, err) for _, title, outcome, _, err in rows if outcome == "failed" and err]
        if errors:
            out.append("**First error per failed test**\n")
            out += [f"- {title}: `{err}`" for title, err in errors]
            out.append("")
    else:
        out.append("**Playwright:** no JSON report was produced (see the log tail below).\n")

    if axe:
        out.append("### axe-core WCAG 2.1 A/AA audit")
        out.append("")
        out.append("Every page must have 0 serious/critical violations; moderate and minor findings are informational.")
        out.append("")
        out.append("| Page | Gate | Serious + critical | Moderate + minor | Rules |\n| :--- | :--- | ---: | ---: | :--- |")
        for page in axe:
            violations = page.get("violations", [])
            hi = [v for v in violations if v.get("impact") in ("serious", "critical")]
            lo = [v for v in violations if v.get("impact") not in ("serious", "critical")]
            rules = ", ".join(
                f"`{v['id']}` ({v.get('impact')}, {v.get('nodes')}: {'; '.join(v.get('targets', [])[:3])})"
                for v in violations
            ) or "none"
            out.append(
                f"| {page['name']} (`{page['path']}`) | {'gated' if page.get('gated') else 'report'} "
                f"| {len(hi)} | {len(lo)} | {rules} |"
            )
        out.append("")

    if args.logdir:
        for name in failed_steps:
            step_tail = tail(str(Path(args.logdir) / f"{name}.log"), 60)
            if step_tail:
                out.append(f"<details open><summary>{name}: log tail (last 60 lines)</summary>\n")
                out.append("```text\n" + step_tail.replace("```", "ʼʼʼ") + "\n```\n</details>\n")
    log_tail = tail(args.log)
    if not ok and log_tail:
        out.append("<details open><summary>Log tail (last 80 lines)</summary>\n")
        out.append("```text\n" + log_tail.replace("```", "ʼʼʼ") + "\n```\n</details>")
    return "\n".join(out)[:60000]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playwright")
    parser.add_argument("--axe")
    parser.add_argument("--log")
    parser.add_argument("--logdir", help="directory with <step>.log files; failed steps get their own tail")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--sha", default="unknown")
    parser.add_argument("--steps", nargs="*", default=[])
    print(render(parser.parse_args()))


if __name__ == "__main__":
    main()
