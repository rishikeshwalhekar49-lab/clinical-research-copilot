"""Independent cross-check of the research question straight from the raw CSVs.

Deliberately written differently from the pipeline (no store, no shared
code except the age rule) so a bug in one is unlikely to hide in the other.
Uses raw IDs in memory only and prints a single number.
"""
import csv
import datetime as dt
from pathlib import Path


def research_answer_from_raw(data_dir: Path) -> int:
    data_dir = Path(data_dir)

    def rd(name):
        with open(data_dir / name, newline="", encoding="utf-8-sig") as fh:
            yield from csv.DictReader(fh)
    birth = {r["Id"]: r["BIRTHDATE"] for r in rd("patients.csv")}
    diabetic = {r["PATIENT"] for r in rd("conditions.csv") if r["CODE"] == "44054006"}
    first = {}
    for r in rd("medications.csv"):
        if "metformin" in r["DESCRIPTION"].lower():
            d = r["START"][:10]
            first[r["PATIENT"]] = min(first.get(r["PATIENT"], d), d)

    def age(b, d):
        b, d = dt.date.fromisoformat(b), dt.date.fromisoformat(d)
        return d.year - b.year - ((d.month, d.day) < (b.month, b.day))

    adults = {p for p, d in first.items() if p in birth and age(birth[p], d) >= 18}
    hits = set()
    for r in rd("observations.csv"):
        p = r["PATIENT"]
        if r["CODE"] == "4548-4" and p in adults and r["DATE"][:10] > first[p]:
            try:
                if float(r["VALUE"]) > 5.7:
                    hits.add(p)
            except ValueError:
                pass
    return len(diabetic & adults & hits)
