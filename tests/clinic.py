"""A made-up clinic for the guard tests. No row comes from any real or public dataset.

43 women with diabetes on metformin: 20 aged 30, 20 aged 50 and 3 aged 80 at their first dose.
15 men with hypertension on lisinopril. One woman also has a condition nobody else has.
"""
import csv
from pathlib import Path

from cdp import badinputs as b
from cdp.pipeline import Pipeline

DIABETES, HYPERTENSION, RARE = "44054006", "38341003", "157141000119108"
LISINOPRIL = "lisinopril 10 MG Oral Tablet"
KEY = b"test-key-not-a-secret"

YOUNG, MIDDLE, OLD, MEN = range(1, 21), range(21, 41), range(41, 44), range(44, 59)


def build_store(folder: Path, key: bytes = KEY) -> Path:
    data, out = Path(folder) / "data", Path(folder) / "out"
    data.mkdir(parents=True)
    people = ([b._patient(i, birth="1980-01-01") for i in YOUNG] + [b._patient(i, birth="1960-01-01") for i in MIDDLE]
              + [b._patient(i, birth="1930-01-01") for i in OLD]
              + [b._patient(i, birth="1960-01-01", gender="M") for i in MEN])
    women = [*YOUNG, *MIDDLE, *OLD]
    conditions = [["2009-01-10", "", b.pid(i), "", DIABETES, "Diabetes"] for i in women]
    conditions += [["2009-01-10", "", b.pid(i), "", HYPERTENSION, "Hypertension"] for i in MEN]
    conditions.append(["2009-01-10", "", b.pid(1), "", RARE, "Rare thing"])

    def dose(i, code, name):
        return ["2010-03-01T09:00:00Z", "", b.pid(i), "", "", code, name, "1", "0", "1", "1", "", ""]

    meds = [dose(i, "860975", b.MET) for i in women] + [dose(i, "314076", LISINOPRIL) for i in MEN]
    labs = [b._a1c(i, "2010-09-01", 7.1) for i in women]
    for name, head, rows in [("patients.csv", b.P_HEAD, people), ("conditions.csv", b.C_HEAD, conditions),
                             ("medications.csv", b.M_HEAD, meds), ("observations.csv", b.O_HEAD, labs)]:
        with open(data / name, "w", newline="") as fh:
            csv.writer(fh).writerows([head, *rows])
    Pipeline(data, out, key, verbose=False).run()
    return out / "clinical.db"
