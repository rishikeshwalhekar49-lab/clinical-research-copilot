"""Percentages and differences between the groups of one question. Plain code: no AI ever sees a number.

Which group is part of another is read from the filters alone. Looking at the patients instead would tell the
user that one group happens to lie inside the other, which is something about those patients.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from .models import compares

_PLACES = ("first", "second", "third", "fourth")
_UP, _DOWN = {">=": 0, ">": 1}, {"<=": 0, "<": 1}       # 1: the limit itself is not included


class Links(NamedTuple):
    shares: list[tuple[int | None, int]]        # (whole, part) as places in the list of groups; None is all patients
    difference: bool                            # between the only two groups


def contains(whole: dict, part: dict) -> bool:
    """Do the filters alone make sure that everyone in `part` is also in `whole`? If unsure, no."""
    for key, value in whole.items():
        other = part.get(key)
        if other is None or not (other >= value if key == "min_age_at_first_drug" else
                                 other <= value if key == "max_age_at_first_drug" else
                                 _lab_contains(value, other) if key == "lab" else other == value):
            return False
    return True


def _lab_contains(whole: dict, part: dict) -> bool:
    if whole["code"] != part["code"] or (whole.get("after_first_drug") and not part.get("after_first_drug")):
        return False
    for strict, sign in ((_UP, 1), (_DOWN, -1)):
        if whole["op"] in strict:
            return part["op"] in strict and \
                (sign * part["value"], strict[part["op"]]) >= (sign * whole["value"], strict[whole["op"]])
    return (part["op"], part["value"]) == (whole["op"], whole["value"])


def links(specs: list[dict], question: str, of_everyone: bool) -> Links:
    """What can be worked out between these groups. Each group is a share of the smallest group around it."""
    around = [[i for i, whole in enumerate(specs) if contains(whole, part) and not contains(part, whole)] for part in specs]
    shares = []
    for part, wholes in enumerate(around):
        closest = [i for i in wholes if not any(i in around[j] for j in wholes)]
        if closest:
            shares.append((closest[0], part))
        elif of_everyone:
            shares.append((None, part))
    return Links(shares, not shares and len(specs) == 2 and compares(question) and not contains(*specs))


def announce(found: Links, total: int) -> str | None:
    """Tells the user before they confirm what they will see besides the counts."""
    if found.difference:
        return "You will also see the difference between the two."
    if not found.shares:
        return None
    if found.shares == [(None, 0)]:
        return f"You will also see it as a percentage of all {total:,} patients."
    parts = [f"the {_PLACES[part]} as a percentage of " + (f"all {total:,} patients" if whole is None else f"the {_PLACES[whole]}")
             for whole, part in found.shares]
    return f"You will also see {', and '.join(parts)}."


def work_out(found: Links, counts: list[dict], total: int, smallest: int, rest: Callable[[int | None, int], int | None]) -> dict | None:
    """Adds "share" to the counts that are part of another group, and returns the difference if there is one.

    `rest(whole, part)` is the number of patients in the whole but not in the part, or None if the guard hides it.
    """
    for whole, part in found.shares:
        size = total if whole is None else counts[whole]["count"]
        if not counts[part]["ok"]:
            continue                    # it already says that it is kept private
        others = None if size is None else rest(whole, part)
        if others is None:
            counts[part]["share"] = {"of": whole, "percent": None, "rest": None, "text":
                "No percentage, because the larger group is kept private." if size is None else
                "No percentage, because it could give away a small group."}
            continue
        around = f"all {total:,} patients" if whole is None else \
            f"{size:,} {counts[whole]['cohort'][0].lower()}{counts[whole]['cohort'][1:]}"
        counts[part]["share"] = {"of": whole, "percent": round(100 * counts[part]["count"] / size, 1), "rest": others,
                                 "text": f"of {around}. The other {others:,} are not in this group."}
    if not found.difference:
        return None
    if not all(count["ok"] for count in counts):
        return {"number": None, "text": "No difference, because one of the groups is kept private."}
    first, second = (count["count"] for count in counts)
    if abs(first - second) < smallest:
        return {"number": None, "text": f"The two groups are fewer than {smallest} patients apart. Numbers that small are never shown."}
    larger, smaller = ("first", "second") if first > second else ("second", "first")
    genders = {count["spec"].get("gender") for count in counts}
    overlap = "" if genders == {"F", "M"} else " Some patients may be in both."
    return {"number": abs(first - second), "text": f"more patients in the {larger} group than in the {smaller}.{overlap}"}
