"""What can be asked about: condition, drug and lab names, never how many patients have them.

A term shared by fewer than k patients is left out. Listing it would confirm that someone in the
store has it, so to a user it must look exactly like a term that does not exist.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict

KINDS = ("condition", "drug", "lab")


class Vocabulary:
    def __init__(self, terms: dict[str, dict[str, str]]):
        self._terms = terms

    @classmethod
    def from_store(cls, db: sqlite3.Connection, k: int) -> Vocabulary:
        # MIN() keeps the choice stable for the few lab codes that have two spellings.
        conditions = db.execute("""SELECT snomed_code, MIN(description) FROM conditions
                                   GROUP BY snomed_code HAVING COUNT(DISTINCT patient_id) >= ?""", (k,))
        labs = db.execute("""SELECT loinc_code, MIN(description) || ' (' || MIN(unit) || ')' FROM observations
                             WHERE value_num IS NOT NULL
                             GROUP BY loinc_code HAVING COUNT(DISTINCT patient_id) >= ?""", (k,))
        # QueryService matches an ingredient inside combination products, so ingredients are terms too.
        takers: dict[str, set[str]] = defaultdict(set)
        for name, patient in db.execute("SELECT DISTINCT generic_name, patient_id FROM medications"):
            for term in {name, *name.split(" / ")}:
                takers[term].add(patient)
        return cls({"condition": dict(conditions.fetchall()),
                    "drug": {name: name for name, who in sorted(takers.items()) if len(who) >= k},
                    "lab": dict(labs.fetchall())})

    def terms(self, kind: str) -> dict[str, str]:
        """{code or name to put in a spec: readable label}"""
        return dict(self._terms[kind])

    def problem(self, spec: dict) -> str | None:
        """Why a spec uses a term we do not offer, worded so an agent can fix it."""
        used = {"condition": spec.get("condition"), "drug": spec.get("drug"), "lab": spec.get("lab", {}).get("code")}
        for kind, term in used.items():
            if term is not None and term not in self._terms[kind]:
                return f"'{term}' is not a {kind} in this dataset's vocabulary; search the vocabulary for the right one"
        return None
