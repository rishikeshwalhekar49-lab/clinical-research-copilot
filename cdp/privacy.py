"""Pseudonymization and date shifting.

Every real identifier is replaced with a keyed hash (HMAC-SHA256). The key
is a local secret that never enters the output, so:
  * the same input ID always maps to the same made-up ID (stable across runs);
  * nobody holding only the output can recompute or reverse the mapping
    (a plain unkeyed hash of a UUID or SSN could be brute-forced).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
import secrets
from pathlib import Path

DEFAULT_KEY_FILE = Path.home() / ".cdp" / "secret.key"
# Whole-year shift, 20 to 200 years back in steps of 4 (46 possible values per patient).
# Whole years, not days: the research question compares calendar dates (an 18th birthday, "a later day").
# A day shift can move a birthday across 29 February and turn an 18-year-old into a 17-year-old;
# a whole-year shift keeps every age-on-a-date and every before/after comparison exactly.
SHIFT_YEARS_MIN, SHIFT_YEARS_MAX = 5, 50   # times 4


def load_or_create_key(key_file: Path | None = None) -> bytes:
    """Key from $CDP_SECRET, else a key file (created on first run, mode 600)."""
    env = os.environ.get("CDP_SECRET")
    if env:
        return env.encode()
    path = Path(key_file) if key_file else DEFAULT_KEY_FILE
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path.read_text().strip().encode()


def _is_leap(y: int) -> bool:
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


class Pseudonymizer:
    def __init__(self, key: bytes, date_shift: bool = True):
        self._key = key
        self.date_shift = date_shift

    def _digest(self, kind: str, raw: str) -> bytes:
        return hmac.new(self._key, f"{kind}:{raw}".encode(), hashlib.sha256).digest()

    def pid(self, raw_patient_id: str) -> str:
        return "P-" + self._digest("patient", raw_patient_id).hex()[:16]

    def eid(self, raw_encounter_id: str) -> str | None:
        return ("E-" + self._digest("encounter", raw_encounter_id).hex()[:16]) if raw_encounter_id else None

    def shift_years(self, raw_patient_id: str, birth: dt.date | None = None) -> int:
        """One fixed offset per patient: -4 x (5..50) years, 0 when disabled.
        Steps of 4 keep leap years as leap years. The only exception is a shift that lands on
        1900, 1800 or 1700 (not leap years): for someone born on 29 February we step to the next
        allowed shift so their birthday survives; other 29 February dates are handled in shift()."""
        if not self.date_shift:
            return 0
        n = int.from_bytes(self._digest("shift", raw_patient_id)[:4], "big")
        span = SHIFT_YEARS_MAX - SHIFT_YEARS_MIN + 1
        for step in range(span):
            years = -4 * (SHIFT_YEARS_MIN + (n + step) % span)
            if birth is None or (birth.month, birth.day) != (2, 29) or _is_leap(birth.year + years):
                return years
        return years

    leap_days_moved = 0   # 29 Feb landing in a non-leap year (only across 1900/1800/1700); reported

    def shift(self, d: dt.date | None, years: int) -> str | None:
        if d is None:
            return None
        y = d.year + years
        if d.month == 2 and d.day == 29 and not _is_leap(y):
            self.leap_days_moved += 1
            return f"{y:04d}-02-28"
        return f"{y:04d}-{d.month:02d}-{d.day:02d}"
