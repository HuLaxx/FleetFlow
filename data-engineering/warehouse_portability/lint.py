"""Portability lint for the dbt_warehouse SQL.

The same dbt models are meant to run on DuckDB (local and CI) and on Snowflake. A few
functions exist on both but return different values, or depend on a Snowflake session
parameter, so a model can build on both warehouses and still disagree. This lint finds
those calls in model and test SQL and points to the portable macro to use instead.

Two checks:

* ``lint_project``: rules over the *source* SQL in ``models/``, ``tests/`` and
  ``analyses/``. Jinja blocks and SQL comments are blanked first (line numbers are kept),
  so text inside ``{{ ... }}`` or ``-- ...`` never matches. ``macros/`` is not scanned:
  that is where dialect-specific code legitimately lives behind ``adapter.dispatch``.
* ``check_compiled``: parses every compiled ``.sql`` file with sqlglot in a target
  dialect (Snowflake in CI) and re-applies the DuckDB-only function rule, so a macro
  that leaks DuckDB syntax into the Snowflake build is caught too.

Usage::

    python -m warehouse_portability.lint data-engineering/dbt_warehouse
    python -m warehouse_portability.lint data-engineering/dbt_warehouse \\
        --compiled data-engineering/dbt_warehouse/target/compiled --dialect snowflake
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

SCANNED_DIRS = ("models", "tests", "analyses")


@dataclass(frozen=True)
class Rule:
    code: str
    pattern: re.Pattern[str]
    message: str


def _fn(*names: str) -> re.Pattern[str]:
    """Match a call to any of ``names`` (case-insensitive, word boundary, optional spaces)."""
    return re.compile(r"\b(" + "|".join(names) + r")\s*\(", re.IGNORECASE)


RULES: tuple[Rule, ...] = (
    Rule(
        "WP001",
        _fn("monthname", "dayname"),
        "monthname()/dayname() return full names on DuckDB but 3-letter abbreviations on "
        "Snowflake; use {{ month_name(col) }} / {{ day_name(col) }}",
    ),
    Rule(
        "WP002",
        re.compile(
            r"\b(?:dayofweek|weekday)\s*\(|\bextract\s*\(\s*(?:dow|dayofweek|weekday)\s+from\b",
            re.IGNORECASE,
        ),
        "day-of-week numbering differs (DuckDB 0 = Sunday; Snowflake follows WEEK_START); "
        "use {{ iso_day_of_week(col) }}",
    ),
    Rule(
        "WP003",
        re.compile(
            r"\breplace\s*\(\s*cast\s*\(.*?\bas\s+(?:varchar|string|text)\s*\)\s*,\s*'-'",
            re.IGNORECASE,
        ),
        "date key built from a date cast to text depends on Snowflake's DATE_OUTPUT_FORMAT; " "use {{ date_key(col) }}",
    ),
    Rule(
        "WP004",
        _fn(
            "read_parquet",
            "read_csv",
            "read_csv_auto",
            "read_json",
            "strftime",
            "strptime",
            "epoch_ms",
            "date_diff",
            "date_add",
            "date_sub",
            "list_value",
            "struct_pack",
            "regexp_matches",
        ),
        "DuckDB-only function; use a dbt cross-database macro (dbt.datediff, dbt.dateadd, ...) "
        "or a project macro with adapter.dispatch",
    ),
    Rule(
        "WP005",
        _fn("iff", "dayofweekiso", "to_varchar", "parse_json", "object_construct", "flatten"),
        "Snowflake-only function in a model; DuckDB (CI) cannot run it. Put it behind adapter.dispatch in macros/",
    ),
    Rule(
        "WP006",
        re.compile(r"\bround\s*\(\s*(?:avg|sum)\s*\(", re.IGNORECASE),
        "rounding a floating-point avg()/sum() depends on summation order and binary halfway values; "
        "use {{ round_fixed(fixed_sum(col), n) }} or {{ round_fixed(fixed_avg(col), n) }}",
    ),
)

# DuckDB-only functions must never reach compiled Snowflake SQL.
COMPILED_RULES = tuple(r for r in RULES if r.code == "WP004")

_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"--[^\n]*")
_STRING = re.compile(r"'(?:[^']|'')*'")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    message: str
    snippet: str


def _blank(match: re.Match[str]) -> str:
    """Replace a match with spaces but keep its newlines, so line numbers stay correct."""
    return re.sub(r"[^\n]", " ", match.group(0))


def strip_non_sql(text: str, *, keep_strings: bool = False) -> str:
    """Blank Jinja blocks, SQL comments and (by default) string literals.

    String literals are blanked so ``'monthname('`` in data never matches; WP003 needs the
    ``'-'`` literal, so it is evaluated with ``keep_strings=True``.
    """
    text = _JINJA.sub(_blank, text)
    text = _BLOCK_COMMENT.sub(_blank, text)
    text = _LINE_COMMENT.sub(_blank, text)
    if not keep_strings:
        text = _STRING.sub(_blank, text)
    return text


def lint_sql(text: str, path: str = "<sql>", rules: Iterable[Rule] = RULES) -> list[Finding]:
    """Return one finding per rule match, with the 1-based line where the match starts."""
    original_lines = text.splitlines()
    variants = {False: strip_non_sql(text), True: strip_non_sql(text, keep_strings=True)}
    findings: list[Finding] = []
    for rule in rules:
        cleaned = variants[rule.code == "WP003"]
        for match in rule.pattern.finditer(cleaned):
            line = cleaned.count("\n", 0, match.start()) + 1
            snippet = original_lines[line - 1].strip() if line <= len(original_lines) else ""
            findings.append(Finding(path, line, rule.code, rule.message, snippet[:160]))
    return sorted(findings, key=lambda f: (f.path, f.line, f.code))


def iter_sql_files(project_dir: Path, subdirs: Iterable[str] = SCANNED_DIRS) -> list[Path]:
    files: list[Path] = []
    for sub in subdirs:
        root = project_dir / sub
        if root.is_dir():
            files.extend(sorted(root.rglob("*.sql")))
    return files


def lint_project(project_dir: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in iter_sql_files(project_dir):
        rel = path.relative_to(project_dir).as_posix()
        findings.extend(lint_sql(path.read_text(encoding="utf-8"), rel))
    return findings


def check_compiled(compiled_dir: Path, dialect: str = "snowflake") -> tuple[int, list[Finding]]:
    """Parse every compiled model/test with sqlglot in ``dialect``.

    Returns the number of files parsed and the findings (parse errors are code WP900).
    """
    import sqlglot  # imported here so the source lint has no third-party dependency
    from sqlglot.errors import ParseError

    files = sorted(compiled_dir.rglob("*.sql"))
    findings: list[Finding] = []
    for path in files:
        rel = path.relative_to(compiled_dir).as_posix()
        text = path.read_text(encoding="utf-8")
        try:
            statements = [s for s in sqlglot.parse(text, read=dialect) if s is not None]
            if not statements:
                raise ParseError("no SQL statement found")
        except ParseError as exc:
            first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            findings.append(Finding(rel, 1, "WP900", f"sqlglot cannot parse as {dialect}: {first}", ""))
        findings.extend(lint_sql(text, rel, COMPILED_RULES))
    return len(files), findings


def format_findings(findings: list[Finding]) -> str:
    return "\n".join(f"{f.path}:{f.line}: {f.code} {f.message}\n    {f.snippet}" for f in findings)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Portability lint for the dbt_warehouse SQL.")
    p.add_argument("project_dir", type=Path)
    p.add_argument("--compiled", type=Path, help="dbt target/compiled directory to parse with sqlglot")
    p.add_argument("--dialect", default="snowflake")
    p.add_argument("--json-out", type=Path)
    a = p.parse_args(argv)

    source_files = iter_sql_files(a.project_dir)
    findings = lint_project(a.project_dir)
    report: dict = {"source_files_scanned": len(source_files), "source_findings": len(findings)}
    if a.compiled:
        parsed, compiled_findings = check_compiled(a.compiled, a.dialect)
        report.update(
            {"compiled_files_parsed": parsed, "dialect": a.dialect, "compiled_findings": len(compiled_findings)}
        )
        if parsed == 0:
            compiled_findings.append(Finding(str(a.compiled), 0, "WP901", "no compiled SQL files found", ""))
        findings += compiled_findings

    report["findings"] = [asdict(f) for f in findings]
    if a.json_out:
        a.json_out.parent.mkdir(parents=True, exist_ok=True)
        a.json_out.write_text(json.dumps(report, indent=2))
    summary = {k: v for k, v in report.items() if k != "findings"}
    print(json.dumps(summary))
    if findings:
        print(format_findings(findings), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
