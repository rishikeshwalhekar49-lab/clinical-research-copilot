"""How much one visitor may use in 24 hours, and what is kept back for the others.

Counts are limited because every decision, also a refusal, tells a little about the data. AI questions are
limited because the free AI allowance (100 requests a day per model) is shared by everyone.
"""
from __future__ import annotations

import os
from typing import NamedTuple


class Limits(NamedTuple):
    counts: int = 60        # different groups one visitor may ask about
    ai: int = 25            # AI questions and AI reviews for one visitor
    ai_everyone: int = 90   # for all visitors together
    ai_kept: int = 30       # the last of these are kept for visitors who have used fewer than `ai_few`
    ai_few: int = 5

    @classmethod
    def from_env(cls) -> Limits:
        return cls(**{name: int(value) for name in cls._fields if (value := os.environ.get(f"LIMIT_{name.upper()}", "").strip())})
