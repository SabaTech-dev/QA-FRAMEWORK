#!/usr/bin/env python3
"""Persist pytest results of one run as JSON: reports/qa/<fecha>-<card>.json.

Usage:
  python3 scripts/qa_persist_results.py --junit <path.xml> --card <card-id> [--commit <sha>] [--dest reports/qa]

Schema:
  { "date": ISO-8601, "card": str, "commit": str|null, "engine": obj|null,
    "results": [ {"id": "<classname>::<name>", "outcome": "passed|failed|error|skipped", "duration": float} ] }
Outcome mapping: <error> -> error, <failure> -> failed, <skipped> -> skipped, none -> passed.
Engine pins (invisible-playwright/invisible-core/playwright) are NOT managed here; pass
QA_ENGINE_JSON='{"invisible-playwright":"0.7.2",...}' to record them, otherwise null.
"""
import argparse, datetime as dt, json, os, sys, xml.etree.ElementTree as ET

def outcome_of(tc):
    for child in tc:
        tag = child.tag.split('}')[-1]
        if tag in ("error", "failure", "skipped"):
            return "error" if tag == "error" else ("failed" if tag == "failure" else "skipped")
    return "passed"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--junit", required=True)
    ap.add_argument("--card", required=True)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--dest", default=None)
    a = ap.parse_args()
    root_repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dest = a.dest or os.path.join(root_repo, "reports", "qa")
    os.makedirs(dest, exist_ok=True)
    try:
        root = ET.parse(a.junit).getroot()
    except Exception as e:
        print(f"[qa-persist] cannot read junit {a.junit}: {e}", file=sys.stderr)
        return 1
    suites = root.iter("testsuite")
    results = []
    for ts in suites:
        for tc in ts.iter("testcase"):
            results.append({
                "id": f"{tc.get('classname','?')}::{tc.get('name','?')}",
                "outcome": outcome_of(tc),
                "duration": float(tc.get("time") or 0.0),
            })
    now = dt.datetime.now(dt.timezone.utc)
    doc = {
        "date": now.isoformat(timespec="seconds"),
        "card": a.card,
        "commit": a.commit or "unknown",
        "engine": None,
        "results": results,
    }
    env_engine = os.environ.get("QA_ENGINE_JSON")
    if env_engine:
        try:
            doc["engine"] = json.loads(env_engine)
        except ValueError:
            pass
    path = os.path.join(dest, f"{now:%Y-%m-%dT%H%M%S}-{a.card}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    print(f"[qa-persist] {len(results)} results -> {path}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
