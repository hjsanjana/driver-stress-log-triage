"""stresslab command line.

  stresslab run PLAN.yaml [--db DSN] [--jsonl FILE] [--only w1,w2] [--out DIR] [--reset]
  stresslab ingest FILE.jsonl --db DSN       (results from another host, e.g. Windows)
  stresslab report --db DSN [--out DIR]
  stresslab parse --dmesg F | --journal F | --windows-xml F | --windows-json F   (triage one log file)

DSN example: postgresql://stress:stress@127.0.0.1/stresslab
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from . import harness, logs, report
from .classify import Classifier

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="stresslab", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rules", default=ROOT / "config" / "rules.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("plan")
    r.add_argument("--db")
    r.add_argument("--jsonl")
    r.add_argument("--only")
    r.add_argument("--out", default="results")
    r.add_argument("--reset", action="store_true", help="drop and recreate the schema first")
    i = sub.add_parser("ingest")
    i.add_argument("jsonl")
    i.add_argument("--db", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("--db", required=True)
    rp.add_argument("--out", default="results")
    pa = sub.add_parser("parse")
    g = pa.add_mutually_exclusive_group(required=True)
    g.add_argument("--dmesg")
    g.add_argument("--journal")
    g.add_argument("--windows-xml")
    g.add_argument("--windows-json")
    a = ap.parse_args(argv)
    classifier = Classifier(a.rules)

    if a.cmd == "parse":
        text = Path(a.dmesg or a.journal or a.windows_xml or a.windows_json).read_text(errors="replace")
        events = (logs.parse_dmesg(text) if a.dmesg else logs.parse_journal_json(text) if a.journal
                  else logs.parse_windows_xml(text) if a.windows_xml else logs.parse_windows_json(text))
        hits = [c for c in (classifier.classify(e) for e in events) if c]
        for c in hits:
            print(f"{c.severity:8s} {c.category:15s} {c.rule:22s} {c.event.message[:100]}")
        print(f"{len(events)} events, {len(hits)} classified")
        return 0

    from .store import Store

    if a.cmd == "ingest":
        st = Store(a.db)
        st.init()
        n = harness.ingest_jsonl(Path(a.jsonl), st, classifier)
        print(f"ingested {n} iterations from {a.jsonl}")
        return 0

    if a.cmd == "report":
        st = Store(a.db)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        report.write(st, out / "triage.md", out / "triage.html")
        print(f"report: {out / 'triage.html'}")
        return 0

    plan = yaml.safe_load(Path(a.plan).read_text())
    plan["_plan_dir"] = str(Path(a.plan).resolve().parent)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    st = None
    if a.db:
        st = Store(a.db)
        st.reset() if a.reset else st.init()
    rec = harness.Recorder(st, Path(a.jsonl) if a.jsonl else None)
    try:
        harness.run_plan(plan, rec, classifier, out, set(a.only.split(",")) if a.only else None)
    finally:
        rec.close()
    if st:
        report.write(st, out / "triage.md", out / "triage.html")
        print(f"report: {out / 'triage.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
