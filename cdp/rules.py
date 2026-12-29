"""Normalization rules: dates, units, generic drug names.

Every rule is a pure function so it can be unit tested on its own.
Anything dataset-specific lives in the tables at the top of this file,
never inside the pipeline code.
"""
from __future__ import annotations

import datetime as dt
import re

# --------------------------------------------------------------------- dates

EARLIEST_DATE = dt.date(1900, 1, 1)


class RuleError(ValueError):
    """Raised when a value breaks a rule. `rule` is a short machine name."""

    def __init__(self, rule: str, reason: str):
        super().__init__(reason)
        self.rule = rule
        self.reason = reason


_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ][0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)?$")


def parse_calendar_date(raw: str, field: str = "date") -> dt.date:
    """Return the calendar date *as written* in the file.

    Files mix plain dates (2001-04-22) and UTC timestamps
    (2003-04-27T10:01:00Z). We use the calendar date as
    written, so we keep the first ten characters and never convert time
    zones (converting would move late-evening events to the next day).
    """
    raw = (raw or "").strip()
    if not raw:
        raise RuleError("blank_required", f"{field} is blank")
    m = _DATE_RE.match(raw)
    if not m:
        raise RuleError("bad_date_format", f"{field} '{raw[:25]}' is not ISO-8601")
    try:
        d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise RuleError("impossible_date", f"{field} '{raw[:10]}' does not exist on the calendar")
    if d < EARLIEST_DATE:
        raise RuleError("impossible_date", f"{field} {d} is before {EARLIEST_DATE}")
    if d > dt.date.today():
        raise RuleError("impossible_date", f"{field} {d} is in the future")
    return d


def age_on(birth: dt.date, on: dt.date) -> int:
    """Whole years completed on a given date."""
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


# --------------------------------------------------------------------- units

# Spelling variants that mean exactly the same unit (factor 1).
UNIT_ALIASES = {
    "[iU]/L": "U/L",
    "IU/L": "U/L",
}

# Per-LOINC canonical unit, conversions into it, and a plausible range
# (in the canonical unit). Codes not listed here get the unit used by the
# majority of their rows as canonical (found in a pre-scan), and rows in
# any other unit are rejected because we cannot convert them safely.
LAB_RULES = {
    "4548-4": {  # HbA1c
        "unit": "%",
        "convert": {"mmol/mol": lambda v: v / 10.929 + 2.15},  # IFCC -> NGSP
        "range": (2.0, 20.0),
    },
    "10834-0": {  # Globulin
        "unit": "g/dL",
        "convert": {"g/L": lambda v: v / 10.0},
        "range": (0.5, 8.0),
    },
    "33914-3": {  # eGFR per 1.73 m2. Its LOINC definition is already
        # normalized to body surface, so 'mL/min' is a label omission.
        "unit": "mL/min/{1.73_m2}",
        "convert": {"mL/min": lambda v: v},
        "range": (0.0, 250.0),
    },
}


def normalize_lab(code: str, value: float, unit: str, majority_unit: str | None):
    """Return (value, canonical_unit, note). note is None or a rule name.

    Raises RuleError for a unit we cannot convert or an implausible value.
    """
    unit = UNIT_ALIASES.get(unit, unit)
    spec = LAB_RULES.get(code)
    if spec is None:
        canonical = UNIT_ALIASES.get(majority_unit, majority_unit) if majority_unit else unit
        if unit != canonical:
            raise RuleError("unconvertible_unit", f"LOINC {code}: '{unit}' cannot be converted to '{canonical}'")
        return value, canonical, None

    canonical, lo, hi = spec["unit"], *spec["range"]
    if unit == canonical:
        converted, note = value, None
    elif unit in spec["convert"]:
        converted, note = spec["convert"][unit](value), "unit_converted"
    else:
        raise RuleError("unconvertible_unit", f"LOINC {code}: no safe conversion from '{unit}' to '{canonical}'")

    if lo <= converted <= hi:
        return round(converted, 4), canonical, note
    # The label may be wrong rather than the number: if the raw number is
    # already plausible in the canonical unit, trust the number, keep it,
    # and log it so a human can review the source system.
    if unit != canonical and lo <= value <= hi:
        return value, canonical, "unit_label_mismatch"
    raise RuleError("implausible_value", f"LOINC {code}: {value} {unit} is outside {lo}-{hi} {canonical}")


# ---------------------------------------------------------- generic drug names

# Brand / pack names with no ingredient in the description.
BRAND_TO_GENERIC = {
    "camila": "norethindrone",
    "errin": "norethindrone",
    "jolivette": "norethindrone",
    "estrostep fe": "ethinyl estradiol / norethindrone",
    "levora": "ethinyl estradiol / levonorgestrel",
    "natazia": "dienogest / estradiol valerate",
    "norinyl": "mestranol / norethindrone",
    "nuvaring": "ethinyl estradiol / etonogestrel",
    "ortho tri-cyclen": "ethinyl estradiol / norgestimate",
    "seasonique": "ethinyl estradiol / levonorgestrel",
    "trinessa": "ethinyl estradiol / norgestimate",
    "yaz": "drospirenone / ethinyl estradiol",
    "mirena": "levonorgestrel",
    "kyleena": "levonorgestrel",
    "liletta": "levonorgestrel",
    "verzenio": "abemaciclib",
    "pulmozyme": "dornase alfa",
    "24hr nicotine transdermal patch": "nicotine",
    "acetaminophen/hydrocodone": "acetaminophen / hydrocodone",
}

# Components whose salt *is* the drug (checked before salts are dropped).
COMPONENT_OVERRIDES = {
    "sodium chloride": "sodium chloride",
    "ferrous sulfate": "ferrous sulfate",
    "calcium carbonate": "calcium carbonate",
    "vitamin b": "cyanocobalamin",  # 'Vitamin B 12' -> the number is part of the name
}

# Salt / form words dropped to get the active moiety.
_SALTS = {
    "hydrochloride", "hydrocholoride", "sodium", "potassium", "sulfate", "acetate",
    "maleate", "bitartrate", "hydrobromide", "succinate", "monohydrate", "bromide",
    "macrocrystals", "propionate", "carbonate", "modified", "porcine", "human",
    "isophane", "regular",
}
_PREFIX = re.compile(r"^(NDA\d+\s+)?(abuse-deterrent\s+)?([\d.]+\s+(ML|HR|ACTUAT)\s+)?", re.I)
_STOP = re.compile(r"\s(\d[\d.]*|\[)|\s(Oral|Injectable|Injection|Topical|Chewable|Extended|Delayed|Drug|Metered|Dry|Transdermal|Prefilled|Pen|Auto|Inhal|Mucosal|Intrauterine)\b", re.I)


def generic_drug_name(description: str) -> str:
    """'24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet' -> 'metformin'."""
    text = (description or "").strip()
    low = text.lower()
    for brand, generic in BRAND_TO_GENERIC.items():
        if low.startswith(brand):
            return generic
    text = re.sub(r"\[[^\]]*\]", " ", text)       # [Brand] tags
    text = re.sub(r"\(([^)]*)\)", r" \1 ", text)   # 'Pulmozyme (Dornase Alfa)' style
    text = _PREFIX.sub("", text)
    parts = []
    for comp in re.split(r"\s/\s", text):
        comp = _PREFIX.sub("", comp.strip())
        m = _STOP.search(" " + comp)
        name = (" " + comp)[: m.start()] if m else " " + comp
        name = " ".join(name.lower().split())
        if name in COMPONENT_OVERRIDES:
            parts.append(COMPONENT_OVERRIDES[name])
            continue
        words = [w for w in name.split() if w not in _SALTS]
        if words:
            parts.append(" ".join(words))
    parts = sorted(set(parts))
    return " / ".join(parts) if parts else low
