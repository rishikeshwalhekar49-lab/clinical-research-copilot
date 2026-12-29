"""What can be asked about: condition, drug and lab names, never how many patients have them.

A term shared by fewer than k patients is left out. Listing it would confirm that someone in the
store has it, so to a user it must look exactly like a term that does not exist.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from difflib import get_close_matches
from typing import NamedTuple

from .synonyms import CONDITIONS, DRUGS, LABS

KINDS = ("condition", "drug", "lab")

# The dataset gives these pairs the same name. Specimens from the official LOINC names (NLM, December 2026).
_BLOOD, _SERUM = " in blood", " in serum or plasma"
LAB_SPECIMEN = {
    "2339-0": _BLOOD, "38483-4": _BLOOD, "6298-4": _BLOOD, "2947-0": _BLOOD, "2069-3": _BLOOD, "49765-1": _BLOOD,
    "6299-2": _BLOOD, "20565-8": _BLOOD, "2345-7": _SERUM, "2160-0": _SERUM, "2823-3": _SERUM, "2951-2": _SERUM,
    "2075-0": _SERUM, "17861-6": _SERUM, "3094-0": _SERUM, "2028-9": _SERUM,
}
_STOP = {"a", "an", "the", "of", "in", "on", "with", "to", "and", "due", "by", "or", "s"}
_CANCER = {"carcinoma", "neoplasm", "tumor", "tumour", "malignant", "cancers"}


class Match(NamedTuple):
    kind: str
    codes: tuple[str, ...]      # empty: nothing found
    sure: bool                  # False: the user has to choose, even from one suggestion


def plain(label: str) -> str:
    """'Osteoporosis (disorder)' -> 'Osteoporosis', 'Glucose in blood (mg/dL)' -> 'Glucose in blood'."""
    return re.sub(r"\s*\([^()]*\)$", "", label)


def split_words(text: str) -> tuple[str, ...]:
    words = re.findall(r"[a-z0-9]+", text.lower().replace("'s", "").replace("’s", ""))
    return tuple(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
                 for w in words if w not in _STOP)


def _loose(words: tuple[str, ...]) -> set[str]:
    return {"cancer" if w in _CANCER else w for w in words}


_SYNONYMS = {"condition": {split_words(k): v for k, v in CONDITIONS.items()}, "drug": {split_words(k): v for k, v in DRUGS.items()},
             "lab": {split_words(k): v for k, v in LABS.items()}}


class Vocabulary:
    def __init__(self, terms: dict[str, dict[str, str]]):
        self._terms = terms
        self._index = {kind: {code: split_words(plain(label)) for code, label in terms[kind].items()} for kind in KINDS}

    @classmethod
    def from_store(cls, db: sqlite3.Connection, k: int) -> Vocabulary:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'vocabulary'").fetchone():
            return cls._from_serving_store(db, k)
        # MIN() keeps the choice stable for the few lab codes that have two spellings.
        conditions = db.execute("""SELECT snomed_code, MIN(description) FROM conditions
                                   GROUP BY snomed_code HAVING COUNT(DISTINCT patient_id) >= ?""", (k,))
        labs = db.execute("""SELECT loinc_code, MIN(description), MIN(unit) FROM observations
                             WHERE value_num IS NOT NULL
                             GROUP BY loinc_code HAVING COUNT(DISTINCT patient_id) >= ?""", (k,))
        # QueryService matches an ingredient inside combination products, so ingredients are terms too.
        takers: dict[str, set[str]] = defaultdict(set)
        for name, patient in db.execute("SELECT DISTINCT generic_name, patient_id FROM medications"):
            for term in {name, *name.split(" / ")}:
                takers[term].add(patient)
        return cls({"condition": dict(conditions.fetchall()),
                    "drug": {name: name for name, who in sorted(takers.items()) if len(who) >= k},
                    "lab": {code: f"{name}{LAB_SPECIMEN.get(code, '')} ({unit})" for code, name, unit in labs}})

    @classmethod
    def _from_serving_store(cls, db: sqlite3.Connection, k: int) -> Vocabulary:
        terms: dict[str, dict[str, str]] = {kind: {} for kind in KINDS}
        for kind, code, label, built_for in db.execute("SELECT kind, code, label, k FROM vocabulary"):
            if built_for != k:
                raise RuntimeError(f"this store was built for groups of {built_for} or more, not {k}; build it again")
            terms[kind][code] = label
        return cls(terms)

    def terms(self, kind: str) -> dict[str, str]:
        """{code or name to put in a spec: readable label}"""
        return dict(self._terms[kind])

    def label(self, kind: str, code: str) -> str:
        return self._terms[kind][code]

    def shown(self, kind: str, code: str) -> str:
        """The label for people: no "(disorder)" tags, but labs keep their unit."""
        return self._terms[kind][code] if kind == "lab" else plain(self._terms[kind][code])

    def problem(self, spec: dict) -> str | None:
        """Why a spec uses a term we do not offer, worded so an agent can fix it."""
        used = {"condition": spec.get("condition"), "drug": spec.get("drug"), "lab": spec.get("lab", {}).get("code")}
        for kind, term in used.items():
            if term is not None and term not in self._terms[kind]:
                return f"'{term}' is not a {kind} in this dataset's vocabulary; search the vocabulary for the right one"
        return None

    # ---------------------------------------------------------- search
    def match(self, kind: str, phrase: str) -> Match:
        """Find what a phrase refers to. Similar spellings are only ever suggested, never assumed:
        prednisone and prednisolone are different drugs."""
        kinds = (kind, *(k for k in KINDS if k != kind))
        for k in kinds:
            if codes := self._find(k, phrase):
                return Match(k, codes, len(codes) == 1)
        for k in kinds:
            known = {w for words in self._index[k].values() for w in words}
            close = [get_close_matches(w, known, 1, 0.8) if len(w) > 4 else [w] * (w in known) for w in split_words(phrase)]
            if close and all(close) and (codes := self._find(k, " ".join(c[0] for c in close))):
                return Match(k, codes, False)
        return Match(kind, (), False)

    def _find(self, kind: str, phrase: str) -> tuple[str, ...]:
        if phrase.strip().lower() in self._terms[kind]:
            return (phrase.strip().lower(),)
        index, found = self._index[kind], {}
        for option in _SYNONYMS[kind].get(split_words(phrase), phrase).split("|"):
            words = split_words(option)
            if not words:
                continue
            exact = [code for code, label in index.items() if sorted(label) == sorted(words)]
            found |= dict.fromkeys(exact or [c for c, label in index.items() if _loose(words) <= _loose(label)])
        return tuple(sorted(found, key=lambda code: (len(index[code]), self._terms[kind][code])))

    def mentions(self, text: str) -> dict[str, Match]:
        """{phrase: match} for vocabulary terms and synonyms written out in a text, longest first."""
        words = split_words(text)
        found, taken = {}, set()
        for size in range(min(8, len(words)), 0, -1):
            for i in range(len(words) - size + 1):
                span, gram = set(range(i, i + size)), words[i:i + size]
                if span & taken:
                    continue
                for kind in KINDS:
                    if gram in _SYNONYMS[kind] or gram in self._index[kind].values():
                        found[" ".join(gram)] = self.match(kind, " ".join(gram))
                        taken |= span
                        break
        return found
