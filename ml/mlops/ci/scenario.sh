#!/usr/bin/env bash
# End-to-end champion/challenger + monitoring scenario on SYNTHETIC data.
#
#   days  0-55  normal regime   -> train gbm v1 (holdout = days 49-55)      expect PROMOTE (first champion)
#   days  0-55                  -> train "mean" v2 (a deliberately bad model) expect REJECT, champion stays v1
#   days 56-62  normal week     -> monitor v1                                expect performance ok, no drift alert
#   days 63-69  regime shift    -> monitor v1                                expect DEGRADED + drift alert on target
#   days 70-83  post-shift      -> retrain gbm v3 on the last 14 days         expect PROMOTE (beats v1 on days 84-90)
#   days 91-97  post-shift      -> monitor v3                                expect performance ok, no drift alert
#
# Usage: scenario.sh OUT_DIR REGISTRY_URI
# Each stage writes report JSON, Markdown and Prometheus textfiles under OUT_DIR/<stage>/.
set -euo pipefail

OUT=${1:?out dir}
REG=${2:?registry uri}
NAME=fleetflow-demand-forecast
DATA="$OUT/synthetic-demand.jsonl"
mkdir -p "$OUT"

run() {  # run STAGE SUBCOMMAND ARGS...
  local stage=$1 sub=$2
  shift 2
  mkdir -p "$OUT/$stage"
  echo "::group::$stage ($sub)"
  python -m fleetflow_mlops "$sub" --data "$DATA" --registry "$REG" --name "$NAME" \
    --report "$OUT/$stage/report.json" --summary-md "$OUT/$stage/summary.md" \
    --metrics-out "$OUT/$stage/$sub.prom" "$@"
  echo "::endgroup::"
}

python -m fleetflow_mlops generate --out "$DATA" --days 98 --seed 7 --shift-from-day 63

run 1-train-v1-gbm          train   --use-days 56 --model gbm  --expect promote --expect-champion 1
run 2-train-v2-mean         train   --use-days 56 --model mean --expect reject  --expect-champion 1
run 3-monitor-normal-week   monitor --use-days 63 --expect-performance ok --expect-no-drift-alerts
run 4-monitor-shifted-week  monitor --use-days 70 --expect-performance degraded --expect-drift-alert target
run 5-retrain-v3-gbm        train   --use-days 91 --model gbm --train-window-days 14 --expect promote --expect-champion 3
run 6-monitor-after-retrain monitor --use-days 98 --expect-performance ok --expect-no-drift-alerts

echo "scenario passed: all six expectations met"
