#!/usr/bin/env bash
# Lista tests flaky: >1 outcome DISTINTO en los últimos 30 días para el MISMO commit.
# Fuente: reports/qa/*.json (persistidos por qa_persist_results.py / qa-run-with-persist.sh).
# Usage:
#   scripts/qa-flaky-scan.sh              # tabla humana + resumen
#   scripts/qa-flaky-scan.sh --json       # JSON machine-readable
#   scripts/qa-flaky-scan.sh --handoff    # sección markdown para el handoff de Alfred Review
# Exit: 0 siempre que el escaneo se complete (aunque no haya datos).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$ROOT/reports/qa"
MODE="human"; [[ "${1:-}" == "--json" ]] && MODE="json"; [[ "${1:-}" == "--handoff" ]] && MODE="handoff"
PYBIN="${PYBIN:-python3}"
exec "$PYBIN" - "$DIR" "$MODE" <<'PYEOF'
import glob, json, sys
from datetime import datetime, timedelta, timezone

directory, mode = sys.argv[1], sys.argv[2]
now = datetime.now(timezone.utc)
cutoff = now - timedelta(days=30)
runs = []
for path in sorted(glob.glob(glob.escape(directory) + "/*.json")):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        when = datetime.fromisoformat(doc["date"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except Exception:
        continue
    if when < cutoff:
        continue
    for r in doc.get("results", []):
        runs.append((doc.get("commit", "unknown"), r["id"], r["outcome"], when))

groups = {}
for commit, tid, outcome, when in runs:
    groups.setdefault((commit, tid), {"outcomes": [], "dates": []})
    g = groups[(commit, tid)]
    g["outcomes"].append(outcome)
    g["dates"].append(when)

flaky = []
for (commit, tid), g in sorted(groups.items()):
    distinct = sorted(set(g["outcomes"]))
    if len(distinct) > 1:
        flaky.append({
            "test": tid, "commit": commit, "outcomes": distinct,
            "counts": {o: g["outcomes"].count(o) for o in distinct},
            "runs": len(g["outcomes"]),
            "first": min(g["dates"]).isoformat(timespec="seconds"),
            "last": max(g["dates"]).isoformat(timespec="seconds"),
        })

if mode == "json":
    print(json.dumps({"window_days": 30, "runs_scanned": len(runs), "flaky": flaky}, ensure_ascii=False, indent=2))
elif mode == "handoff":
    print("### Flaky tests (30 días, mismo commit)")
    if not flaky:
        print("- Ninguno detectado (runs escaneados: %d)." % len(runs))
    else:
        print("| test | commit | outcomes | runs |")
        print("|---|---|---|---|")
        for f in flaky:
            oc = ", ".join(f"{k}={v}" for k, v in f["counts"].items())
            print(f"| {f['test']} | {f['commit']} | {oc} | {f['runs']} |")
    print(f"Fuente: reports/qa/*.json · scripts/qa-flaky-scan.sh (ventana 30d)")
else:
    if not runs:
        print("qa-flaky-scan: sin datos en reports/qa/ (persiste runs con qa-run-with-persist.sh)")
    else:
        for f in flaky:
            oc = ", ".join(f"{k}={v}" for k, v in f["counts"].items())
            print(f"FLAKY {f['test']} @ {f['commit']}: {oc} ({f['runs']} runs, {f['first']} → {f['last']})")
        if not flaky:
            print("qa-flaky-scan: 0 flaky")
    print(f"resumen: {len(runs)} resultados escaneados, {len(groups)} tests, {len(flaky)} flaky (30d, mismo commit)")
sys.exit(0)
PYEOF
