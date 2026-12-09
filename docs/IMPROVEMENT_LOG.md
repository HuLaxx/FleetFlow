# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

## 2026-11-23 - Pipeline observability: run metrics, dbt source freshness, failure alerts

**Branch:** `improve/pipeline-observability-20261123` (backlog item 4)

**What changed**

- `data-engineering/observability/`: stdlib-only package `fleetflow_observability`
  - run store (JSONL; SQL via DB-API with upsert, tested on SQLite and PostgreSQL),
    `track_run` context manager and `track -- <cmd>` CLI that record duration,
    rows, status and error, and alert on failure without masking it;
  - parser for dbt `sources.json` that independently recomputes every freshness
    verdict from the timestamps and thresholds (dbt's exclusive `>` rule);
  - Prometheus text exposition (atomic textfile writes for node_exporter);
  - alerts: Slack-compatible webhook with retry/backoff (no retry on 4xx except
    429), http(s)-only URL validation, JSON-state de-duplication window, log sink;
  - Airflow `on_failure_callback` / `on_success_callback` (no Airflow import).
- `data-engineering/dbt/models/schema.yml`: freshness SLAs + `loaded_at_field` on
  `orders`, `drivers`, `routes`, `route_stops`; reference tables explicitly have none.
- `monitoring/alerts/pipeline_alerts.yml` (5 rules) + `promtool` unit tests;
  `prometheus.yml` loads them; `docker-compose.yml` mounts them and adds
  node_exporter with the textfile collector.
- Airflow DAGs `daily_optimization` and `hourly_forecast` wire the callbacks via
  an optional import.
- `.github/workflows/observability.yml`: unit tests + lint, promtool, a real
  `dbt source freshness` run against PostGIS with a **synthetic** stale ->
  recovered scenario, webhook delivery check, and a live node_exporter +
  Prometheus run asserting alerts fire and then resolve; results posted as a PR
  comment with log tails on failure.

**Evidence**

- Local (Python 3.13, sandbox without network; no dbt/PostGIS/Docker available):
  `pytest` 86 passed, 1 skipped (PostgreSQL store test needs a DSN); ruff and
  black clean.
- CI, workflow `Pipeline observability`, run 45093416417 on commit `9e1efe0`
  (GitHub-hosted ubuntu-latest, Python 3.11; all data **synthetic**):
  - `unit`: 87 passed, 0 failed, 0 skipped (including the PostgreSQL 16 run-store
    test); line+branch coverage of `fleetflow_observability` 98%; ruff 0.16.9 and
    black 26.5.1 clean; both DAG files compile.
  - `promtool` (Prometheus v2.53.2): `check config`, `check rules` and
    `test rules` passed (4 rule-test groups, 5 rules).
  - `e2e`: real `dbt source freshness` (dbt-core 1.8.8, dbt-postgres 1.8.2,
    PostGIS 15-3.3). Stale scenario: dbt exited 1 with orders=pass, routes=pass,
    drivers=warn (30 h old), route_stops=error (50 h old); every verdict matched
    the independent recomputation. After real `UPDATE`s fired the schema's
    `updated_at` triggers, all 4 sources passed and dbt exited 0. The webhook
    receiver got exactly 3 alerts (failed dbt run, drivers warn, route_stops error).
    In a live node_exporter v1.8.2 + Prometheus v2.53.2 run, the stale metrics fired
    `FleetflowPipelineRunFailed` and `FleetflowSourceFreshnessError{table="route_stops"}`,
    left `FleetflowSourceFreshnessWarn{table="drivers"}` pending (15 m `for`), and
    did not fire for orders. After the recovered metrics were swapped in, no
    alerts were active.
  - The first CI run failed only on black formatting (CI pinned black 24 while
    local used 26). Fixed by pinning the linters to the local versions.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** no real paging endpoint is configured; Airflow
callbacks are tested with Airflow-shaped context objects, not a running
Airflow; SLA values are reasonable defaults, not agreed with an operations team.

## 2026-12-09 - Frontend: honest loading, empty and error states and an accessibility pass

**Branch:** `improve/frontend-states-a11y-20261209` (backlog item 4) · PR #42

**What changed**

- `frontend/src/lib/ui-state.ts` (new, dependency-free): one resolver for
  `loading | error | empty | filtered-empty | ready`, in which an error always
  wins over stale data. `formatStat` never renders a made-up 0.
  `describeQueryError` produces one plain sentence with no stack, URL or SQL.
  The retry policy is one retry for transient errors and none for 4xx.
- `frontend/src/components/ui/async-state.tsx` (new): shared skeleton
  (`role=status`, `aria-busy`), error (`role=alert` + working retry) and empty
  or filtered-empty surfaces.
- Operator dashboard `/demo/live`:
  - Orders, drivers and stat tiles use the new states. Before this change an
    API outage showed "No orders found", zeros, and a hard-coded "System Online".
  - Header status is now the real `/api/health` probe, shared with the demo
    banner through React Query. Refresh re-fetches every query.
  - The search box, notification bell and date picker were removed: none of
    them was backed by a feature. Sidebar links now go to real pages.
  - The layout is responsive. It used a fixed 12-column grid on every screen.
- Optimization dialog: `role=dialog`/`aria-modal`, labelled fields, focus
  moves in, Tab is trapped, Escape closes, and focus returns to the opener.
  Errors are in plain language, with no `alert()` and no `console.log`.
- Site-wide:
  - a skip link and one `<main id="main-content">` per page;
  - `aria-current`, named nav landmarks, and a mobile menu with
    `aria-expanded`, `aria-controls` and a label;
  - decorative icons hidden from assistive technology, and "opens in a new
    tab" text on external links;
  - a global `:focus-visible` ring and Framer Motion `reducedMotion="user"`;
  - contrast fixes, and new `not-found.tsx` and `error.tsx` pages.
- Tests:
  - `e2e/ui-state.spec.ts`: 6 unit tests;
  - `e2e/ui-states.spec.ts`: 7 browser tests. The offline-API test uses no
    mocks, because no FastAPI runs in CI;
  - `e2e/a11y-audit.spec.ts`: axe-core 4.10.3 WCAG 2.1 A/AA audit of 10 views.
- New workflow `.github/workflows/frontend-ux-a11y.yml`: type-check, eslint on
  the touched files, `next build` plus the standalone server, the three specs,
  and a PR comment with per-test results, the axe table and per-step log tails.

**Evidence**

- Local (no network, no `node_modules`): the 6 `ui-state` unit tests passed
  under `tsx` with a minimal `@playwright/test` shim, and `tsc --strict` was
  clean on `ui-state.ts`. Nothing else could run locally.
- CI, workflow `Frontend UX and accessibility`,
  [run 48402387192](https://github.com/HuLaxx/FleetFlow/actions/runs/48402387192)
  on commit `3caa82d` (ubuntu-24.04, Node 24, Chromium, production
  `next build` standalone server, no FastAPI; browser fixtures are **synthetic**):
  - type-check, lint and build all passed;
  - Playwright: **23 passed, 0 failed, 0 flaky** in 89.8 s;
  - axe: **0 serious/critical and 0 moderate/minor violations** on all 10
    audited views. These are the dashboard (offline, with data, empty), the
    404 page, `/`, `/demo`, `/tracking`, `/architecture`, `/tech-stack` and
    `/portfolio`.
  - The whole offline-API test took 4.1 s. That covers page load, the error
    state appearing after the single 750 ms retry, and a manual retry. The
    error state therefore appears within seconds; the old default retry policy
    waited about 7 s. This is a CI observation, not a benchmark.
- The first CI run
  ([48401715678](https://github.com/HuLaxx/FleetFlow/actions/runs/48401715678),
  commit `467c3b3`) passed all 23 tests but failed for two reasons:
  - eslint found 3 unused imports in `driver-assignment.tsx`, a file that
    already existed;
  - axe found 1 serious rule on `/` (`aria-prohibited-attr`, 3 nodes: an
    `aria-label` on role-less spans in `routing-proof.tsx`).

  Both were fixed, and the audit was then made blocking for every page.
- The existing `FleetFlow frontend quality` workflow (all e2e specs on
  `next dev`) also passed on this PR.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:**

- axe finds about a third to half of WCAG issues. No screen-reader session
  (NVDA/VoiceOver) and no manual zoom/reflow check was done.
- The audit covers Chromium desktop only. The mobile check is limited to the
  menu button state.
- The dashboard still has no data in the public deployment, because FastAPI is
  not hosted. That is now shown honestly as "API offline" instead of as zeros.
