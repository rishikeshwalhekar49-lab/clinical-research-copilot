"""Count patients straight from the raw CSV files, to check the app against.

Shares no code with cdp/ or copilot/ and is written differently on purpose, so that one mistake is unlikely to be in
both. Real patient ids stay in memory; nothing here writes them anywhere.

A filter: {"condition": SNOMED code, "drug": part of the drug's name, "min_age"/"max_age": at the first dose,
           "gender": "F"/"M", "lab": {"code": LOINC, "op": ">", "value": 5.7, "after_first_dose": true}}
"""
import csv
import operator
from collections import defaultdict
from itertools import product
from pathlib import Path
from sys import intern

FILES = ("patients.csv", "conditions.csv", "medications.csv", "observations.csv")
OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}


class Raw:
    def __init__(self, folder: Path):
        patients, conditions, medications, observations = (self._rows(Path(folder) / name) for name in FILES)
        self.born, self.gender = {}, {}
        for row in patients:
            self.born[row["Id"]], self.gender[row["Id"]] = row["BIRTHDATE"], row["GENDER"]
        self.with_condition = defaultdict(set)
        for row in conditions:
            self.with_condition[row["CODE"]].add(row["PATIENT"])
        self.doses = defaultdict(list)          # drug name as written -> (day, patient)
        for row in medications:
            self.doses[row["DESCRIPTION"].lower()].append((row["START"][:10], row["PATIENT"]))
        self.results = defaultdict(list)        # LOINC code -> (day, patient, number)
        for row in observations:
            if row["TYPE"] == "numeric":
                self.results[row["CODE"]].append((intern(row["DATE"][:10]), intern(row["PATIENT"]), float(row["VALUE"])))

    @staticmethod
    def _rows(path: Path):
        with open(path, newline="", encoding="utf-8-sig") as file:
            yield from csv.DictReader(file)

    def patients(self, wanted: dict) -> frozenset:
        group = {p for p in self.born if wanted.get("gender") in (None, self.gender[p])}
        if "condition" in wanted:
            group &= self.with_condition[wanted["condition"]]
        first: dict[str, str] = {}
        if "drug" in wanted:
            for name, doses in self.doses.items():
                if wanted["drug"] in name:
                    for day, patient in doses:
                        first[patient] = min(day, first.get(patient, day))
            group = {p for p in group if p in first
                     and wanted.get("min_age", 0) <= self._birthdays(p, first[p]) <= wanted.get("max_age", 999)}
        if "lab" in wanted:
            lab = wanted["lab"]
            holds = OPS[lab["op"]]
            group &= {patient for day, patient, number in self.results[lab["code"]] if holds(number, lab["value"])
                      and (not lab.get("after_first_dose") or day > first.get(patient, "9999"))}
        return frozenset(group)

    def _birthdays(self, patient: str, day: str) -> int:
        """Full years lived on that day. ISO dates compare like text, so no calendar is needed."""
        born = self.born[patient]
        return int(day[:4]) - int(born[:4]) - (day[5:] < born[5:])


def exposed(groups: list[frozenset], k: int = 10) -> str | None:
    """What someone who was told the sizes of these groups (each asked about in a different way) can work out, or None.

    Tries every way to add and subtract the groups. If each patient ends up counted once or not at all, the result is
    the size of a real group. The app's own check (copilot/audit.py) works in a different way.
    """
    if any(len(group) < k for group in groups):
        return "a small group was counted directly"
    if len(set(groups)) < len(groups):
        return "two answers together show that everyone in a group has something in common"
    everyone = frozenset().union(*groups)
    for signs in product((-1, 0, 1), repeat=len(groups)):
        used = [(sign, group) for sign, group in zip(signs, groups) if sign]
        times = [sum(sign for sign, group in used if patient in group) for patient in everyone]
        if set(times) <= {0, 1} and 0 < sum(times) < k:
            return f"{len(used)} answers together give the size of a small group"
    return None
