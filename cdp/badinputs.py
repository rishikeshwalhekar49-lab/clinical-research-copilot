"""A small, fully made-up data folder with planted bad inputs.

No row here comes from the real dataset: IDs, names and dates are invented.
Used by the unit tests and by `python -m cdp demo`.

Clean part: 12 adult women (T01-T12) with Diabetes, metformin from
2010-03-01 and an HbA1c of 7.1 % six months later, so they all count.
T13 (a man) and T14 only have an HbA1c on the same day they started
metformin, so they do not count unless a bad row changes that.
T15 started metformin at age 10, so never counts.
"""
from __future__ import annotations

import csv
from pathlib import Path

P_HEAD = ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "PREFIX", "FIRST", "LAST", "SUFFIX", "MAIDEN",
          "MARITAL", "RACE", "ETHNICITY", "GENDER", "BIRTHPLACE", "ADDRESS", "CITY", "STATE", "COUNTY", "ZIP", "LAT",
          "LON", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE"]
C_HEAD = ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"]
M_HEAD = ["START", "STOP", "PATIENT", "PAYER", "ENCOUNTER", "CODE", "DESCRIPTION", "BASE_COST", "PAYER_COVERAGE",
          "DISPENSES", "TOTALCOST", "REASONCODE", "REASONDESCRIPTION"]
O_HEAD = ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]
MET = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"
A1C = "Hemoglobin A1c/Hemoglobin.total in Blood"


def pid(i: int) -> str:
    return f"00000000-test-0000-0000-{i:012d}"


def _patient(i, birth="1960-05-05", gender="F", death=""):
    return [pid(i), birth, death, f"999-00-{i:04d}", f"S9900{i:04d}", f"X0000{i:04d}X", "Ms.", f"Testfirst{i}",
            f"Testlast{i}", "", "", "M", "white", "nonhispanic", gender, "Nowhere  MA  US", f"{i} Fake Street",
            "Faketown", "Massachusetts", "Fake County", "01000", "42.0", "-71.0", "0", "0"]


def _a1c(i, date, value, unit="%"):
    return [f"{date}T09:00:00Z", pid(i), "", "4548-4", A1C, str(value), unit, "numeric"]


# Each planted bad input: (what it is, file, expected rule, text in its reason)
CASES = [
    ("HbA1c sent in mmol/mol (53) instead of %", "observations.csv", "unit_converted", ""),
    ("HbA1c in an impossible unit (mg/dL)", "observations.csv", "unconvertible_unit", "mg/dL"),
    ("HbA1c of 57 % (an IFCC number with a % label)", "observations.csv", "implausible_value", "57"),
    ("Impossible calendar date 2019-02-30", "observations.csv", "impossible_date", "2019-02-30"),
    ("Lab dated in the future (2099)", "observations.csv", "impossible_date", "2099"),
    ("Diagnosis dated before the patient was born", "conditions.csv", "event_before_birth", ""),
    ("Record for a patient who does not exist", "medications.csv", "unknown_patient", ""),
    ("Exact duplicate lab row", "observations.csv", "exact_duplicate", ""),
    ("Lab row with a blank PATIENT", "observations.csv", "blank_required", "PATIENT"),
    ("Numeric lab whose value is the word 'high'", "observations.csv", "non_numeric_value", ""),
    ("Prescription that stops before it starts", "medications.csv", "stop_before_start", ""),
    ("Patient with no birth date", "patients.csv", "blank_required", "BIRTHDATE"),
]


def build(folder: Path) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    patients = [_patient(i) for i in range(1, 13)] + [_patient(13, gender="M"), _patient(14),
                                                       _patient(15, birth="2000-01-01")]
    bad_patient = _patient(16)
    bad_patient[1] = ""                                   # no birth date
    patients.append(bad_patient)

    conditions = [["2009-01-10", "", pid(i), "", "44054006", "Diabetes"] for i in range(1, 16)]
    conditions.append(["1950-01-01", "", pid(1), "", "38341003", "Hypertension"])      # before birth

    meds = [["2010-03-01T09:00:00Z", "", pid(i), "", "", "860975", MET, "1", "0", "1", "1", "44054006", "Diabetes"]
            for i in range(1, 16)]
    meds.append(["2011-01-01T09:00:00Z", "", pid(999), "", "", "860975", MET, "1", "0", "1", "1", "", ""])  # unknown
    meds.append(["2012-05-01T09:00:00Z", "2012-04-01T09:00:00Z", pid(2), "", "", "860975", MET,
                 "1", "0", "1", "1", "", ""])                                                     # stop < start

    obs = [_a1c(i, "2010-09-01", 7.1) for i in range(1, 13)]
    obs += [_a1c(13, "2010-03-01", 6.8), _a1c(14, "2010-03-01", 6.8)]                   # same day: not counted
    obs += [
        _a1c(13, "2011-02-01", 53, "mmol/mol"),     # converts to 7.0 % -> T13 now counts
        _a1c(14, "2011-02-01", 140, "mg/dL"),       # cannot convert -> rejected, T14 still does not count
        _a1c(14, "2011-03-01", 57, "%"),            # implausible -> rejected
        _a1c(5, "2019-02-30", 6.0),                 # impossible date
        _a1c(5, "2099-01-01", 6.0),                 # future
        _a1c(1, "2010-09-01", 7.1),                 # exact duplicate of T01's row
        ["2010-09-01T09:00:00Z", "", "", "4548-4", A1C, "7.0", "%", "numeric"],      # blank patient
        ["2010-09-01T09:00:00Z", pid(6), "", "4548-4", A1C, "high", "%", "numeric"],  # non-numeric
    ]
    for name, head, rows in [("patients.csv", P_HEAD, patients), ("conditions.csv", C_HEAD, conditions),
                             ("medications.csv", M_HEAD, meds), ("observations.csv", O_HEAD, obs)]:
        with open(folder / name, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(head)
            w.writerows(rows)
    return folder


# Queries built to single someone out, and what should happen.
ATTACKS = [
    ("Ask for one patient by ID", {"patient_id": pid(1)}),
    ("Narrow filter that matches one man", {"condition": "44054006", "gender": "M"}),
    ("SQL injection in a filter", {"condition": "44054006' OR '1'='1"}),
    ("Research question (allowed, 13 patients)", None),
    ("Same question restricted to women: 12, differs from 13 by one person",
     {"condition": "44054006", "drug": "metformin", "min_age_at_first_drug": 18,
      "lab": {"code": "4548-4", "op": ">", "value": 5.7, "after_first_drug": True}, "gender": "F"}),
]
