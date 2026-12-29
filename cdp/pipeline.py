"""Ingestion + normalization + pseudonymization in one streaming pass per file.

Order matters: patients are loaded first so every other record can be
checked against a known patient, their birth date and their death date.

Nothing is dropped silently. Each row that is rejected or removed lands in
the `rejects` table with the file, its line number, the rule and a reason,
and each rule's total lands in `rule_counts`.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .privacy import Pseudonymizer
from .rules import RuleError, generic_drug_name, normalize_lab, parse_calendar_date
from .store import AUDIT_SCHEMA, INDEXES, SCHEMA

REQUIRED_COLUMNS = {
    "patients.csv": {"Id", "BIRTHDATE", "DEATHDATE", "GENDER", "RACE", "ETHNICITY"},
    "conditions.csv": {"START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"},
    "medications.csv": {"START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"},
    "observations.csv": {"DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"},
}
BATCH = 50_000


class LayoutError(Exception):
    """The data folder does not have the expected files or columns."""


@dataclass
class PatientInfo:
    pid: str
    birth: dt.date
    death: dt.date | None
    shift: int


class Pipeline:
    def __init__(self, data_dir: Path, out_dir: Path, key: bytes, date_shift: bool = True, verbose: bool = True):
        self.data_dir = Path(data_dir)
        self.out_dir = Path(out_dir)
        self.db_path = self.out_dir / "clinical.db"
        self.audit_path = self.out_dir / "audit.db"
        self.pz = Pseudonymizer(key, date_shift=date_shift)
        self.verbose = verbose
        self.patients: dict[str, PatientInfo] = {}
        self.counts: Counter = Counter()          # (file, rule, action) -> rows
        self.rows_in: Counter = Counter()
        self.rows_out: Counter = Counter()
        self._rejects: list[tuple] = []

    # ------------------------------------------------------------ helpers
    def log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    def reject(self, file: str, line: int, rule: str, reason: str, raw_pid: str | None = None, action: str = "rejected"):
        pid = self.pz.pid(raw_pid) if raw_pid else None
        self._rejects.append((file, line, rule, reason, pid))
        self.counts[(file, rule, action)] += 1

    def note(self, file: str, rule: str, action: str, n: int = 1):
        self.counts[(file, rule, action)] += n

    def _open(self, name: str):
        path = self.data_dir / name
        if not path.exists():
            raise LayoutError(f"missing file: {path}")
        fh = open(path, newline="", encoding="utf-8-sig")
        reader = csv.reader(fh)
        header = next(reader, None) or []
        missing = REQUIRED_COLUMNS[name] - set(header)
        if missing:
            fh.close()
            raise LayoutError(f"{name} is missing columns: {sorted(missing)}")
        return fh, reader, {c: i for i, c in enumerate(header)}, len(header)

    def _rows(self, name: str):
        """Yield (line_no, dict) and handle exact duplicates + ragged rows."""
        fh, reader, idx, width = self._open(name)
        seen: set[bytes] = set()
        with fh:
            for line_no, row in enumerate(reader, start=2):
                self.rows_in[name] += 1
                if len(row) != width:
                    pid = row[idx["PATIENT"]] if "PATIENT" in idx and len(row) > idx["PATIENT"] else None
                    self.reject(name, line_no, "malformed_row", f"{len(row)} fields, expected {width}", pid)
                    continue
                digest = hashlib.blake2b("\x1f".join(row).encode(), digest_size=16).digest()
                if digest in seen:
                    pid = row[idx["PATIENT"]] if "PATIENT" in idx else row[idx["Id"]]
                    self.reject(name, line_no, "exact_duplicate", "identical to an earlier row; first copy kept",
                                pid, action="removed")
                    continue
                seen.add(digest)
                yield line_no, {c: row[i].strip() for c, i in idx.items()}

    def _patient_for(self, name: str, line: int, raw_pid: str) -> PatientInfo | None:
        if not raw_pid:
            self.reject(name, line, "blank_required", "PATIENT is blank")
            return None
        p = self.patients.get(raw_pid)
        if p is None:
            self.reject(name, line, "unknown_patient", "PATIENT does not match any loaded patient", raw_pid)
        return p

    def _event_date(self, name, line, raw, field, p: PatientInfo, raw_pid) -> dt.date | None:
        try:
            d = parse_calendar_date(raw, field)
        except RuleError as e:
            self.reject(name, line, e.rule, e.reason, raw_pid)
            return None
        if d < p.birth:
            self.reject(name, line, "event_before_birth", f"{field} is before the patient's birth date", raw_pid)
            return None
        return d

    def _optional_date(self, name, line, raw, field, raw_pid, start: dt.date):
        """STOP dates: blank means ongoing. Returns (ok, date)."""
        if not raw:
            self.note(name, f"blank_{field.lower()}_kept_as_ongoing", "kept_null")
            return True, None
        try:
            d = parse_calendar_date(raw, field)
        except RuleError as e:
            self.reject(name, line, e.rule, e.reason, raw_pid)
            return False, None
        if d < start:
            # START is still a real prescription event (and the research
            # question needs it), so keep the row and only drop the broken end.
            self.note(name, "stop_before_start_stop_cleared", "repaired")
            return True, None
        return True, d

    def _after_death(self, name, d: dt.date, p: PatientInfo) -> int:
        if p.death and d > p.death:
            # Kept, not rejected: death certificates and QALY/DALY summaries
            # are legitimately recorded after the death date.
            self.note(name, "event_after_death_flagged", "flagged")
            return 1
        return 0

    def _flush(self, db, table: str, rows: list, ncols: int):
        if rows:
            db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * ncols)})", rows)
            self.rows_out[table] += len(rows)
            rows.clear()

    # ------------------------------------------------------------ stages
    def load_patients(self, db):
        name = "patients.csv"
        out = []
        for line, r in self._rows(name):
            raw = r["Id"]
            if not raw:
                self.reject(name, line, "blank_required", "Id is blank")
                continue
            if raw in self.patients:
                self.reject(name, line, "duplicate_patient_id", "Id already loaded with different details; first kept", raw)
                continue
            try:
                birth = parse_calendar_date(r["BIRTHDATE"], "BIRTHDATE")
                death = parse_calendar_date(r["DEATHDATE"], "DEATHDATE") if r["DEATHDATE"] else None
            except RuleError as e:
                self.reject(name, line, e.rule, e.reason, raw)
                continue
            if death and death < birth:
                self.reject(name, line, "death_before_birth", "DEATHDATE is before BIRTHDATE", raw)
                continue
            if not r["GENDER"]:
                self.note(name, "blank_gender_set_unknown", "filled")
            p = PatientInfo(self.pz.pid(raw), birth, death, self.pz.shift_years(raw, birth))
            self.patients[raw] = p
            out.append((p.pid, self.pz.shift(birth, p.shift), self.pz.shift(death, p.shift),
                        r["GENDER"] or "unknown", r["RACE"] or None, r["ETHNICITY"] or None))
        # Names, SSN, driver's licence, passport, address, city, county, zip,
        # lat/lon, birthplace, maiden name and costs are never read into the store.
        self.note(name, "identifiers_dropped(names,ssn,drivers,passport,address,birthplace,geo,zip)", "dropped",
                  len(out))
        self._flush(db, "patients", out, 6)

    def load_conditions(self, db):
        name = "conditions.csv"
        out = []
        for line, r in self._rows(name):
            raw = r["PATIENT"]
            p = self._patient_for(name, line, raw)
            if not p:
                continue
            if not r["CODE"]:
                self.reject(name, line, "blank_required", "CODE is blank", raw)
                continue
            start = self._event_date(name, line, r["START"], "START", p, raw)
            if not start:
                continue
            ok, stop = self._optional_date(name, line, r["STOP"], "STOP", raw, start)
            if not ok:
                continue
            out.append((p.pid, self.pz.eid(r["ENCOUNTER"]), self.pz.shift(start, p.shift),
                        self.pz.shift(stop, p.shift), r["CODE"], r["DESCRIPTION"], self._after_death(name, start, p)))
            if len(out) >= BATCH:
                self._flush(db, "conditions", out, 7)
        self._flush(db, "conditions", out, 7)

    def load_medications(self, db):
        name = "medications.csv"
        out = []
        generic_cache: dict[str, str] = {}
        for line, r in self._rows(name):
            raw = r["PATIENT"]
            p = self._patient_for(name, line, raw)
            if not p:
                continue
            if not r["CODE"] or not r["DESCRIPTION"]:
                self.reject(name, line, "blank_required", "CODE or DESCRIPTION is blank", raw)
                continue
            start = self._event_date(name, line, r["START"], "START", p, raw)
            if not start:
                continue
            ok, stop = self._optional_date(name, line, r["STOP"], "STOP", raw, start)
            if not ok:
                continue
            desc = r["DESCRIPTION"]
            if desc not in generic_cache:
                generic_cache[desc] = generic_drug_name(desc)
            self.note(name, "timestamp_reduced_to_calendar_date", "normalized")
            out.append((p.pid, self.pz.eid(r["ENCOUNTER"]), self.pz.shift(start, p.shift),
                        self.pz.shift(stop, p.shift), r["CODE"], desc, generic_cache[desc],
                        r.get("REASONCODE") or None, self._after_death(name, start, p)))
            if len(out) >= BATCH:
                self._flush(db, "medications", out, 9)
        self._flush(db, "medications", out, 9)
        self.drug_map = generic_cache

    def _majority_units(self) -> dict[str, str]:
        """Pre-scan: the most common unit per LOINC code becomes its default."""
        fh, reader, idx, _ = self._open("observations.csv")
        c: dict[str, Counter] = defaultdict(Counter)
        with fh:
            for row in reader:
                try:
                    if row[idx["TYPE"]] == "numeric":
                        c[row[idx["CODE"]]][row[idx["UNITS"]]] += 1
                except IndexError:
                    pass
        return {code: units.most_common(1)[0][0] for code, units in c.items()}

    def load_observations(self, db):
        name = "observations.csv"
        majority = self._majority_units()
        out = []
        for line, r in self._rows(name):
            raw = r["PATIENT"]
            p = self._patient_for(name, line, raw)
            if not p:
                continue
            if not r["CODE"]:
                self.reject(name, line, "blank_required", "CODE is blank", raw)
                continue
            d = self._event_date(name, line, r["DATE"], "DATE", p, raw)
            if not d:
                continue
            if not r["ENCOUNTER"]:
                self.note(name, "blank_encounter_kept_null", "kept_null")
            vtype = r["TYPE"] or ("numeric" if r["UNITS"] else "text")
            value_num = value_text = None
            unit = r["UNITS"] or None
            if r["VALUE"] == "":
                self.reject(name, line, "blank_required", "VALUE is blank", raw)
                continue
            if vtype == "numeric":
                try:
                    v = float(r["VALUE"])
                except ValueError:
                    self.reject(name, line, "non_numeric_value", f"numeric result '{r['VALUE'][:20]}' is not a number", raw)
                    continue
                if not r["UNITS"]:
                    self.reject(name, line, "missing_unit", "numeric result has no unit", raw)
                    continue
                try:
                    value_num, unit, note = normalize_lab(r["CODE"], v, r["UNITS"], majority.get(r["CODE"]))
                except RuleError as e:
                    self.reject(name, line, e.rule, e.reason, raw)
                    continue
                if note:
                    self.note(name, f"{note}:{r['CODE']}:{r['UNITS']}->{unit}", "normalized")
                elif r["UNITS"] != unit:
                    self.note(name, f"unit_alias:{r['UNITS']}->{unit}", "normalized")
            else:
                value_text = r["VALUE"]
            self.note(name, "timestamp_reduced_to_calendar_date", "normalized")
            out.append((p.pid, self.pz.eid(r["ENCOUNTER"]), self.pz.shift(d, p.shift), r["CODE"], r["DESCRIPTION"],
                        value_num, value_text, unit, r["UNITS"] or None, vtype, self._after_death(name, d, p)))
            if len(out) >= BATCH:
                self._flush(db, "observations", out, 11)
        self._flush(db, "observations", out, 11)

    # ------------------------------------------------------------ run
    def run(self) -> dict:
        t0 = time.time()
        for f in REQUIRED_COLUMNS:                       # fail fast on layout
            self._open(f)[0].close()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.unlink()
        db = sqlite3.connect(self.db_path)
        db.executescript(SCHEMA)
        for stage, fn in [("patients", self.load_patients), ("conditions", self.load_conditions),
                          ("medications", self.load_medications), ("observations", self.load_observations)]:
            self.log(f"  loading {stage} ...")
            fn(db)
        if self.audit_path.exists():
            self.audit_path.unlink()
        audit = sqlite3.connect(self.audit_path)
        audit.executescript(AUDIT_SCHEMA)
        audit.executemany("INSERT INTO rejects VALUES (?,?,?,?,?)", self._rejects)
        audit.commit()
        audit.close()
        db.executemany("INSERT INTO rule_counts VALUES (?,?,?,?)",
                       [(f, r, a, n) for (f, r, a), n in sorted(self.counts.items())])
        db.executescript(INDEXES)
        info = {
            "data_dir_name": self.data_dir.name,
            "date_shift": ("per patient, whole years back (20-200, steps of 4)" if self.pz.date_shift else "off"),
            "leap_days_moved_to_feb_28": self.pz.leap_days_moved,
            "rows_in": json.dumps(dict(self.rows_in)),
            "rows_out": json.dumps(dict(self.rows_out)),
            "seconds": f"{time.time() - t0:.1f}",
        }
        db.executemany("INSERT INTO run_info VALUES (?,?)", info.items())
        db.commit()
        db.close()
        self.write_reports()
        return info

    def write_reports(self):
        lines = ["# Pipeline report", "", "| File | Rows in | Rows stored |", "|---|---|---|"]
        tables = {"patients.csv": "patients", "conditions.csv": "conditions",
                  "medications.csv": "medications", "observations.csv": "observations"}
        for f, t in tables.items():
            lines.append(f"| {f} | {self.rows_in[f]:,} | {self.rows_out[t]:,} |")
        lines += ["", "## Rules and rows affected", "", "| File | Rule | Action | Rows |", "|---|---|---|---|"]
        for (f, r, a), n in sorted(self.counts.items()):
            lines.append(f"| {f} | {r} | {a} | {n:,} |")
        lines += ["", "## Generic drug names", "", "| Source description | Generic |", "|---|---|"]
        for d, g in sorted(getattr(self, "drug_map", {}).items()):
            lines.append(f"| {d} | {g} |")
        (self.out_dir / "pipeline_report.md").write_text("\n".join(lines) + "\n")
