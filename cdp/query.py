"""Aggregate-only query API over the de-identified store.

Researchers describe a cohort with a small JSON spec; they only ever get a
count back, never a row. Three safety layers:

1. Validation: only whitelisted keys, operators and types. Anything that
   points at one person (an ID, a name, an exact birth date) is refused.
2. Small-cell suppression: a count under K (10) is never shown, including 0.
3. Differencing guard (own feature): a count is also refused when its cohort
   differs from a cohort this client was already told about by fewer than K
   patients, because subtracting the two answers would expose that handful.
   That includes a difference of 0: "43 on metformin" then "43 women on
   metformin" would reveal that every one of them is a woman.

Checking and recording happen under one lock, so two simultaneous requests
cannot both be checked against a history that misses the other one.

Cohort spec (all keys optional, all combined with AND):
{
  "condition": "44054006",                 # SNOMED code, any date
  "drug": "metformin",                     # generic name (exact ingredient)
  "min_age_at_first_drug": 18,             # needs "drug"
  "max_age_at_first_drug": 65,
  "lab": {"code": "4548-4", "op": ">", "value": 5.7,
          "after_first_drug": true},       # needs "drug" when true
  "gender": "F"
}
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

from .rules import age_on

K_MIN = 10
ALLOWED_KEYS = {"condition", "drug", "min_age_at_first_drug", "max_age_at_first_drug", "lab", "gender"}
IDENTIFYING_KEYS = {"patient", "patient_id", "id", "name", "first", "last", "ssn", "address", "birth_date",
                    "birthdate", "encounter", "encounter_id", "zip", "passport", "drivers"}
LAB_OPS = {">": ">", ">=": ">=", "<": "<", "<=": "<=", "=": "="}

RESEARCH_QUESTION = {
    "condition": "44054006",
    "drug": "metformin",
    "min_age_at_first_drug": 18,
    "lab": {"code": "4548-4", "op": ">", "value": 5.7, "after_first_drug": True},
}


class QueryError(ValueError):
    pass


def spec_key(spec: dict) -> str:
    """One text form per question, so asking the same thing again is recognised."""
    s = dict(spec)
    if "drug" in s:
        s["drug"] = s["drug"].strip().lower()
    if "lab" in s:
        lab = {**s["lab"], "value": float(s["lab"]["value"])}
        if not lab.get("after_first_drug"):
            lab.pop("after_first_drug", None)
        s["lab"] = lab
    return json.dumps(s, sort_keys=True)


def refusal(code: str, reason: str) -> dict:
    """`code` is for programs: "invalid" can be fixed and retried, the privacy codes must not be."""
    return {"ok": False, "refused": True, "count": None, "code": code, "reason": reason}


class QueryService:
    def __init__(self, db_path: Path | str, k: int = K_MIN, audit: bool = True,
                 guard_log: Path | str | None = None):
        self.db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        self.k = k
        self.audit = audit
        # client -> list of (frozenset(cohort), spec) already answered
        self._answered: dict[str, list[tuple[frozenset, dict]]] = {}
        self.log: list[dict] = []
        self._lock = threading.RLock()
        # Optional persisted memory for the differencing guard, so it also works across separate
        # CLI calls and server restarts. Cohorts are stored as short hashes of the pseudonyms.
        self.guard_log = Path(guard_log) if guard_log else None
        if self.guard_log and self.guard_log.exists():
            for client, entries in json.loads(self.guard_log.read_text()).items():
                self._answered[client] = [(frozenset(e["cohort"]), e["spec"]) for e in entries]

    def close(self) -> None:
        """Release the database file (Windows will not delete a file that is still open)."""
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _save_guard(self) -> None:
        if self.guard_log:
            data = {c: [{"spec": spec, "cohort": sorted(co)} for co, spec in v] for c, v in self._answered.items()}
            self.guard_log.write_text(json.dumps(data))

    # ---------------------------------------------------------- validation
    def validate(self, spec: dict) -> dict:
        if not isinstance(spec, dict) or not spec:
            raise QueryError("a query must be a non-empty JSON object")
        lowered = {k.lower() for k in spec}
        if lowered & IDENTIFYING_KEYS:
            raise QueryError(f"individual-level filters are not allowed: {sorted(lowered & IDENTIFYING_KEYS)}")
        unknown = set(spec) - ALLOWED_KEYS
        if unknown:
            raise QueryError(f"unknown filter(s): {sorted(unknown)}; allowed: {sorted(ALLOWED_KEYS)}")
        for key in ("condition", "drug", "gender"):
            if key in spec and (not isinstance(spec[key], str) or not spec[key].strip() or len(spec[key]) > 80):
                raise QueryError(f"'{key}' must be a short non-empty string")
        for key in ("min_age_at_first_drug", "max_age_at_first_drug"):
            if key in spec:
                if not isinstance(spec[key], int) or isinstance(spec[key], bool) or not 0 <= spec[key] <= 130:
                    raise QueryError(f"'{key}' must be a whole number from 0 to 130")
                if "drug" not in spec:
                    raise QueryError(f"'{key}' needs a 'drug'")
        if "lab" in spec:
            lab = spec["lab"]
            if not isinstance(lab, dict) or not {"code", "op", "value"} <= set(lab):
                raise QueryError("'lab' needs code, op and value")
            if set(lab) - {"code", "op", "value", "after_first_drug"}:
                raise QueryError("'lab' only takes code, op, value, after_first_drug")
            if lab["op"] not in LAB_OPS:
                raise QueryError(f"lab op must be one of {list(LAB_OPS)}")
            if not isinstance(lab["value"], (int, float)) or isinstance(lab["value"], bool):
                raise QueryError("lab value must be a number")
            if lab.get("after_first_drug") and "drug" not in spec:
                raise QueryError("'after_first_drug' needs a 'drug'")
        return spec

    # ---------------------------------------------------------- cohort
    def _cohort(self, spec: dict) -> set[str]:
        sets: list[set[str]] = []
        q = self.db.execute
        if "condition" in spec:
            sets.append({r[0] for r in q("SELECT DISTINCT patient_id FROM conditions WHERE snomed_code = ?",
                                         (spec["condition"],))})
        if "gender" in spec:
            sets.append({r[0] for r in q("SELECT patient_id FROM patients WHERE gender = ?", (spec["gender"],))})
        first_drug: dict[str, str] = {}
        if "drug" in spec:
            drug = spec["drug"].strip().lower()
            # match the ingredient inside combination products too ('a / b')
            rows = q("""SELECT m.patient_id, MIN(m.start_date), p.birth_date
                        FROM medications m JOIN patients p USING (patient_id)
                        WHERE m.generic_name = ? OR m.generic_name LIKE ? OR m.generic_name LIKE ?
                              OR m.generic_name LIKE ?
                        GROUP BY m.patient_id""",
                     (drug, f"{drug} / %", f"% / {drug}", f"% / {drug} / %")).fetchall()
            lo = spec.get("min_age_at_first_drug", 0)
            hi = spec.get("max_age_at_first_drug", 200)
            for pid, first, birth in rows:
                age = age_on(dt.date.fromisoformat(birth), dt.date.fromisoformat(first))
                if lo <= age <= hi:
                    first_drug[pid] = first
            sets.append(set(first_drug))
        if "lab" in spec:
            lab = spec["lab"]
            op = LAB_OPS[lab["op"]]
            rows = q(f"SELECT patient_id, obs_date FROM observations WHERE loinc_code = ? AND value_num {op} ?",
                     (lab["code"], float(lab["value"])))
            if lab.get("after_first_drug"):
                # strictly a later calendar day than the first drug date
                sets.append({pid for pid, d in rows if pid in first_drug and d > first_drug[pid]})
            else:
                sets.append({pid for pid, _ in rows})
        cohort = set.intersection(*sets) if sets else set()
        return cohort

    # ---------------------------------------------------------- guard
    # Subclasses can keep the history elsewhere by overriding the next three methods.
    def _exclusive(self):
        """Held from reading the history until the answer is recorded."""
        return self._lock

    def _history(self, client: str) -> list[tuple[frozenset, dict]]:
        return self._answered.get(client, [])

    def _remember(self, client: str, cohort: frozenset, spec: dict) -> None:
        self._answered.setdefault(client, []).append((cohort, spec))
        self._save_guard()

    def _prepare(self, spec: dict) -> tuple[dict, frozenset]:
        """Validated spec and its cohort as short hashes. Raises QueryError."""
        spec = self.validate(spec)
        return spec, frozenset(hashlib.sha256(p.encode()).hexdigest()[:12] for p in self._cohort(spec))

    def _refusal(self, spec: dict, cohort: frozenset, history: list[tuple[frozenset, dict]]) -> dict | None:
        """Why this cohort's count must not be shown, or None if it may be."""
        if len(cohort) < self.k:
            return refusal("small_count", f"fewer than {self.k} patients match; small counts are never shown")
        if self._already_answered(spec, cohort, history):
            return None
        if any(len(cohort ^ prev) < self.k for prev, _ in history):
            return refusal("too_close",
                           f"this cohort differs from one you already asked about by fewer than {self.k} "
                           f"patients, so the two answers together could single someone out")
        return None

    @staticmethod
    def _already_answered(spec, cohort, history) -> bool:
        key = spec_key(spec)
        return any(prev == cohort and spec_key(prev_spec) == key for prev, prev_spec in history)

    # ---------------------------------------------------------- public
    def check(self, spec: dict, client: str = "default") -> dict:
        """Dry run: {"ok": True} if count() would answer now, else the refusal. Shows and records no count."""
        try:
            spec, cohort = self._prepare(spec)
        except QueryError as e:
            return refusal("invalid", str(e))
        with self._exclusive():
            return self._refusal(spec, cohort, self._history(client)) or {"ok": True}

    def count(self, spec: dict, client: str = "default") -> dict:
        started = time.time()
        try:
            spec, cohort = self._prepare(spec)
        except QueryError as e:
            return self._done(client, spec, refusal("invalid", str(e)), started)
        with self._exclusive():
            history = self._history(client)
            res = self._refusal(spec, cohort, history)
            if res is None:
                res = {"ok": True, "count": len(cohort)}
                if not self._already_answered(spec, cohort, history):
                    self._remember(client, cohort, spec)
        return self._done(client, spec, res, started)

    def _done(self, client, spec, res, started):
        if self.audit:
            self.log.append({"client": client, "query": spec, "result": res,
                             "ms": round((time.time() - started) * 1000, 1),
                             "query_hash": hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]})
        return res

    def research_question(self, client: str = "default") -> dict:
        return self.count(dict(RESEARCH_QUESTION), client)
