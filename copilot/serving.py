"""Build the small store the website uses: python -m copilot.serving

It answers every question the full store answers, with the same patients, but leaves out what counting
does not need: race, ethnicity, death dates, visit IDs, text results, and every condition, drug and lab
shared by fewer than k patients. Less to load, and less to lose if the server is ever broken into.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from cdp.query import K_MIN

from .vocab import KINDS, Vocabulary

SCHEMA = """
CREATE TABLE patients (patient_id TEXT PRIMARY KEY, birth_date TEXT NOT NULL, gender TEXT) WITHOUT ROWID;
CREATE TABLE conditions (snomed_code TEXT, patient_id TEXT, PRIMARY KEY (snomed_code, patient_id)) WITHOUT ROWID;
CREATE TABLE medications (generic_name TEXT, patient_id TEXT, start_date TEXT,
                          PRIMARY KEY (generic_name, patient_id)) WITHOUT ROWID;
CREATE TABLE observations (loinc_code TEXT, value_num REAL, obs_date TEXT, patient_id TEXT,
                           PRIMARY KEY (loinc_code, value_num, obs_date, patient_id)) WITHOUT ROWID;
CREATE TABLE vocabulary (kind TEXT, code TEXT, label TEXT, k INTEGER);
"""


def build(source: Path | str, target: Path | str, k: int = K_MIN) -> Path:
    if not Path(source).is_file():
        raise FileNotFoundError(f"{source} does not exist; run the cdp pipeline first")
    target = Path(target)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    full = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    small = sqlite3.connect(partial)
    try:
        vocabulary = Vocabulary.from_store(full, k)
        offered = {kind: set(vocabulary.terms(kind)) for kind in KINDS}
        small.executescript(SCHEMA)
        small.executemany("INSERT INTO vocabulary VALUES (?, ?, ?, ?)",
                          [(kind, code, label, k) for kind in KINDS for code, label in vocabulary.terms(kind).items()])
        small.executemany("INSERT INTO patients VALUES (?, ?, ?)",
                          full.execute("SELECT patient_id, birth_date, gender FROM patients"))
        small.executemany("INSERT OR IGNORE INTO conditions VALUES (?, ?)", (
            row for row in full.execute("SELECT snomed_code, patient_id FROM conditions") if row[0] in offered["condition"]))
        # A rare combination stays if one of its ingredients can be asked about. Only the first dose matters.
        small.executemany("INSERT INTO medications VALUES (?, ?, ?)", (
            row for row in full.execute("""SELECT generic_name, patient_id, MIN(start_date) FROM medications
                                           GROUP BY generic_name, patient_id""")
            if {row[0], *row[0].split(" / ")} & offered["drug"]))
        small.executemany("INSERT OR IGNORE INTO observations VALUES (?, ?, ?, ?)", (
            row for row in full.execute("""SELECT loinc_code, value_num, obs_date, patient_id FROM observations
                                           WHERE value_num IS NOT NULL""") if row[0] in offered["lab"]))
        small.commit()
        small.execute("VACUUM")
    finally:
        small.close()
        full.close()
    partial.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default="output/clinical.db")
    parser.add_argument("--target", default="output/serving.db")
    args = parser.parse_args()
    path = build(args.source, args.target)
    print(f"{path}: {path.stat().st_size / 2**20:.0f} MB")
