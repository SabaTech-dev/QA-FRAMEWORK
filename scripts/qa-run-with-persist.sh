#!/usr/bin/env bash
# Run pytest with per-run JSON persistence (reports/qa/<fecha>-<card>.json).
# Usage: scripts/qa-run-with-persist.sh <card-id> [pytest args...]
#   PYBIN env overrides python3. Exit code = pytest exit code (persistencia SIEMPRE intenta, incluso en fallo).
set -uo pipefail
CARD="${1:-}"; shift || true
if [[ -z "$CARD" ]]; then echo "usage: $0 <card-id> [pytest args...]" >&2; exit 2; fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYBIN="${PYBIN:-python3}"
JUNIT="$(mktemp -t qa-junit-XXXXXX.xml)"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
"$PYBIN" -m pytest "${@:-tests}" -v --tb=short --junitxml="$JUNIT"
RET=$?
if [[ -s "$JUNIT" ]]; then
  "$PYBIN" "$ROOT/scripts/qa_persist_results.py" --junit "$JUNIT" --card "$CARD" --commit "$COMMIT" || true
else
  echo "[qa-run-with-persist] junit vacío/ausente (¿crash?): nada persistido" >&2
fi
rm -f "$JUNIT"
exit $RET
