"""Command line.

  python -m cdp run   --data DIR [--out output] [--no-date-shift]
  python -m cdp ask   [--db output/clinical.db]
  python -m cdp count --condition 44054006 --drug metformin ...
  python -m cdp serve [--db output/clinical.db] [--port 8080]
  python -m cdp demo  --data DIR        # full end-to-end demo
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import badinputs
from .pipeline import LayoutError, Pipeline
from .privacy import load_or_create_key
from .query import RESEARCH_QUESTION, QueryService
from .verify import research_answer_from_raw

DEFAULT_OUT = Path("output")


def cmd_run(a) -> int:
    key = load_or_create_key(a.key_file)
    print(f"Pipeline: {a.data} -> {a.out}  (date shift {'on' if not a.no_date_shift else 'off'})")
    try:
        info = Pipeline(Path(a.data), Path(a.out), key, date_shift=not a.no_date_shift).run()
    except LayoutError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(f"  rows in : {info['rows_in']}\n  rows out: {info['rows_out']}\n  took {info['seconds']} s")
    print(f"  report  : {Path(a.out) / 'pipeline_report.md'}")
    res = QueryService(Path(a.out) / "clinical.db").research_question()
    print(f"\nResearch question answer: {res.get('count', res)}")
    return 0


def _service(a) -> QueryService:
    """Query service whose differencing guard remembers earlier answers across CLI calls."""
    log = Path(a.db).with_name("guard_log.json")
    if getattr(a, "reset_guard", False) and log.exists():
        log.unlink()
    return QueryService(a.db, guard_log=log)


def cmd_ask(a) -> int:
    print(json.dumps(_service(a).research_question(), indent=2))
    return 0


def cmd_count(a) -> int:
    spec = {}
    if a.condition:
        spec["condition"] = a.condition
    if a.drug:
        spec["drug"] = a.drug
    if a.min_age is not None:
        spec["min_age_at_first_drug"] = a.min_age
    if a.gender:
        spec["gender"] = a.gender
    if a.lab:
        code, op, value = a.lab
        spec["lab"] = {"code": code, "op": op, "value": float(value), "after_first_drug": a.after_first_drug}
    if a.json:
        spec = json.loads(a.json)
    print(json.dumps(_service(a).count(spec), indent=2))
    return 0


def cmd_serve(a) -> int:
    from .api import serve
    serve(a.db, port=a.port)
    return 0


def _banner(t):
    print("\n" + "=" * 72 + f"\n{t}\n" + "=" * 72)


def cmd_demo(a) -> int:
    key = load_or_create_key(a.key_file)
    out = Path(a.out)

    _banner("1. Pipeline on the real data (pseudonymized + date-shifted)")
    Pipeline(Path(a.data), out, key, date_shift=True).run()
    with QueryService(out / "clinical.db") as svc:
        shifted = svc.research_question()["count"]
    db = sqlite3.connect(out / "clinical.db")
    for f, r, act, n in db.execute("SELECT * FROM rule_counts ORDER BY source_file, rows DESC"):
        print(f"  {f:17s} {act:10s} {n:>9,}  {r}")
    db.close()

    _banner("2. Research question")
    print("  Adults (18+ at first metformin) with Diabetes (SNOMED 44054006) and an")
    print("  HbA1c > 5.7 % on a later day than their first metformin date:")
    print(f"  ANSWER = {shifted}")

    _banner("3. Correctness checks")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        Pipeline(Path(a.data), Path(tmp), key, date_shift=False, verbose=False).run()
        with QueryService(Path(tmp) / "clinical.db") as svc:
            unshifted = svc.research_question()["count"]
    raw = research_answer_from_raw(Path(a.data))
    print(f"  with date shifting    : {shifted}")
    print(f"  without date shifting : {unshifted}")
    print(f"  independent raw-CSV   : {raw}")
    print("  " + ("ALL AGREE" if shifted == unshifted == raw else "MISMATCH - investigate"))

    _banner("4. Privacy check: no source identifier anywhere in the output")
    print("  " + privacy_scan(Path(a.data), out / "clinical.db"))

    _banner("5. Bad inputs (planted in a made-up folder)")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = badinputs.build(Path(tmp) / "bad")
        Pipeline(folder, Path(tmp) / "out", key, verbose=False).run()
        bdb = sqlite3.connect(Path(tmp) / "out" / "clinical.db")
        adb = sqlite3.connect(Path(tmp) / "out" / "audit.db")
        for what, file, rule, hint in badinputs.CASES:
            hit = bdb.execute("SELECT action FROM rule_counts WHERE source_file=? AND rule LIKE ?",
                              (file, rule + "%")).fetchone()
            reason = adb.execute("SELECT reason FROM rejects WHERE source_file=? AND rule=? AND reason LIKE ? LIMIT 1",
                                 (file, rule, f"%{hint}%")).fetchone()
            status = (hit[0].upper() if hit else "NOT CAUGHT")
            detail = reason[0] if reason else {"normalized": "converted and kept",
                                               "repaired": "row kept, bad STOP date cleared"}.get(hit[0] if hit else "", "")
            print(f"  [{status:10s}] {what}\n               -> {rule}: {detail}")
        bdb.close()
        adb.close()

        _banner("6. Queries built to single out a patient")
        svc = QueryService(Path(tmp) / "out" / "clinical.db")
        for what, spec in badinputs.ATTACKS:
            res = svc.research_question("attacker") if spec is None else svc.count(spec, "attacker")
            shown = f"count = {res['count']}" if res.get("ok") else f"REFUSED: {res['reason']}"
            print(f"  {what}\n      -> {shown}")
        svc.close()
    return 0


def privacy_scan(data_dir: Path, db_path: Path) -> str:
    """Check that no patient Id, SSN, licence, passport, name or street address
    from the source appears anywhere in the output store.

    Tokenizes every distinct text value in every output column and intersects
    with the identifiers from patients.csv (fast: set lookups, not substring scans).
    """
    import csv
    import re
    needles = set()
    with open(data_dir / "patients.csv", newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            for k in ("Id", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN", "ADDRESS"):
                if r.get(k):
                    needles.add(r[k].lower())
    db = sqlite3.connect(db_path)
    seen = set()
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        for col in [c[1] for c in db.execute(f"PRAGMA table_info({table})")]:
            for (v,) in db.execute(f"SELECT DISTINCT {col} FROM {table} WHERE typeof({col})='text'"):
                low = v.lower()
                seen.add(low)
                seen.update(re.findall(r"[\w-]+", low))
    db.close()
    leaks = needles & seen
    return f"checked {len(needles):,} source identifiers against {len(seen):,} output values -> " + (
        f"{len(leaks)} LEAKS e.g. {sorted(leaks)[:3]}" if leaks else "0 found (clean)")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cdp", description="Mini Clinical Data Platform")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="ingest, normalize and pseudonymize a data folder")
    r.add_argument("--data", required=True, help="folder with patients/conditions/medications/observations.csv")
    r.add_argument("--out", default=DEFAULT_OUT)
    r.add_argument("--no-date-shift", action="store_true")
    r.add_argument("--key-file", default=None, help="secret key file (default ~/.cdp/secret.key or $CDP_SECRET)")
    r.set_defaults(fn=cmd_run)

    q = sub.add_parser("ask", help="answer the research question")
    q.add_argument("--db", default=DEFAULT_OUT / "clinical.db")
    q.add_argument("--reset-guard", action="store_true", help="forget earlier answers (new analyst session)")
    q.set_defaults(fn=cmd_ask)

    c = sub.add_parser("count", help="count patients for a cohort (aggregate only)")
    c.add_argument("--db", default=DEFAULT_OUT / "clinical.db")
    c.add_argument("--condition")
    c.add_argument("--drug")
    c.add_argument("--min-age", type=int)
    c.add_argument("--gender")
    c.add_argument("--lab", nargs=3, metavar=("LOINC", "OP", "VALUE"))
    c.add_argument("--after-first-drug", action="store_true")
    c.add_argument("--json", help="full cohort spec as JSON")
    c.add_argument("--reset-guard", action="store_true", help="forget earlier answers (new analyst session)")
    c.set_defaults(fn=cmd_count)

    s = sub.add_parser("serve", help="run the HTTP query API")
    s.add_argument("--db", default=DEFAULT_OUT / "clinical.db")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(fn=cmd_serve)

    d = sub.add_parser("demo", help="run everything and print the demo")
    d.add_argument("--data", required=True)
    d.add_argument("--out", default=DEFAULT_OUT)
    d.add_argument("--key-file", default=None)
    d.set_defaults(fn=cmd_demo)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
