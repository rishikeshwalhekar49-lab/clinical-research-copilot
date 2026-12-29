"""Read a question without any AI, for when the AI is down or used up.

It knows the vocabulary, genders, ages and one lab limit, and gives up rather than guess. The user confirms the
result in words, together with every word that was not used: without an AI, nothing else would notice them.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from .describe import exclusions
from .models import genders_in
from .vocab import Vocabulary, split_words

_MORE, _LESS = r"(?:more|greater|higher|older)", r"(?:less|fewer|lower|younger)"
_OPS = [(">=", rf"at least|at or above|{_MORE} than or equal to|(?:no|not) (?:{_LESS} than|under|below)|>=|≥"),
        ("<=", rf"at most|up to|at or below|{_LESS} than or equal to|(?:no|not) (?:{_MORE} than|over|above)|<=|≤"),
        (">", rf"above|over|{_MORE} than|>"), ("<", rf"below|under|{_LESS} than|<")]
_NUMBER = r"\d+(?:\.\d+)?"
_LIMIT = re.compile("(?:" + "|".join(rf"(?P<op{i}>\b(?:{words})|{words})" for i, (_, words) in enumerate(_OPS))
                    + rf")\s*(?P<number>{_NUMBER})(?![\d,])", re.IGNORECASE)
_OR_MORE = re.compile(rf"(?P<number>{_NUMBER})\s*(?:%|years?(?: old)?)?\s*(?:or|and)\s+"
                      r"(?:(?P<more>over|above|older|more|higher)|under|below|younger|less|lower)\b(?!\s*(?:than\s*)?\d)", re.IGNORECASE)
_BETWEEN = re.compile(r"\b(?:aged?|ages|between)\s+(\d{1,3})\s*(?:-|–|to|and)\s*(\d{1,3})\b(?!\s*%)", re.IGNORECASE)
# What stands right before or after a number that is an age, or that surely is not one.
_AGE_AFTER = re.compile(r"\b(?:aged?|ages|patients|people|those|adults|wom[ae]n|m[ae]n|males?|females?)\s*$", re.IGNORECASE)
_AGE_THEN = re.compile(r"\s*years?\b", re.IGNORECASE)
_OTHER_AFTER = re.compile(r"\bfor\s*$", re.IGNORECASE)
_OTHER_THEN = re.compile(r"\s*(?:%|[mµ]?c?g\b|ml\b|units?\b|days?\b|weeks?\b|months?\b|times?\b)", re.IGNORECASE)
_LATER = re.compile(r"\b(?:later|after(?:wards)?|since starting|while on|following)\b", re.IGNORECASE)
_COMPARE = re.compile(r"\b(?:compare|versus|vs|each)\b", re.IGNORECASE)

# Words that ask for a count or are covered by a filter. Every other word is shown to the user as not included.
_KNOWN = set("""how many much what number count total show me tell find give i we want need to know is are was were be been
    there of the a an and in on at by for from with who whom that which whose as this these those it its their they them any
    all patient patients people person persons subject subjects participants group groups
    has have had having did do does please can could you ever take takes took taken taking receive received receiving
    use used using prescribed started starting start begin began given diagnosed
    level levels result results reading readings value values lab
    woman women female females man men male males girl girls boy boys lady ladies adult adults age aged ages year years old
    older younger above over more greater higher than least below under less lower most up between no not equal""".split())
_ORDER = {"after", "afterwards", "later", "since", "while", "following", "then"}


class Reading(NamedTuple):
    specs: list[dict]           # still to be validated and confirmed
    unread: list[str]           # words it did not use; numbers are found by describe.left_out


class _Limit(NamedTuple):
    at: int
    op: str
    value: float
    age: bool | None            # None: could be either


def read(question: str, vocabulary: Vocabulary) -> Reading | None:
    """None if the question is better left to the user."""
    limits, rest = _limits(question)
    if exclusions(question) or re.search(r"\bor\b", rest, re.IGNORECASE):
        return None             # filters can only narrow a group down
    spec, lab, mentions = {}, None, vocabulary.mentions(question)
    for phrase, match in mentions.items():
        if len(match.codes) != 1 or match.kind in spec or (match.kind == "lab" and lab):
            return None         # more than one meaning, or two of a kind, which do not fit in one count
        if match.kind == "lab":
            lab = match.codes[0]
        else:
            spec[match.kind] = match.codes[0]
    known = {word for phrase in mentions for word in phrase.split()} | _KNOWN

    if lab:
        numbers = [limit for limit in limits if not limit.age]
        if len(numbers) != 1:
            return None         # "high HbA1c" has no limit to filter by, and one count can't use two
        limit = numbers[0]
        limits = [other for other in limits if other.age]
        after = "drug" in spec and bool(_LATER.search(question))
        spec["lab"] = {"code": lab, "op": limit.op, "value": limit.value, "after_first_drug": after}
        unit = vocabulary.label("lab", lab).rpartition("(")[2].lower().replace("%", "percent")
        known |= {*re.findall(r"[a-z]\w*", unit), re.sub(r"\W", "", unit)} | (_ORDER if after else set())
    if not spec:
        return None
    if "drug" in spec:
        spec |= _ages(question, limits)

    genders = genders_in(question)
    if len(genders) == 2 and _COMPARE.search(question):
        specs = [{**spec, "gender": gender} for gender in "FM"]
        known |= {"compare", "versus", "vs", "each"}
    else:
        specs = [{**spec, "gender": genders.pop()} if len(genders) == 1 else spec]
    unread = [word for word in re.findall(r"[^\W\d_][\w'’-]*", rest)
              if word.lower() not in known and not set(split_words(word)) & known]
    return Reading(specs, list(dict.fromkeys(unread)))


def _limits(question: str) -> tuple[list[_Limit], str]:
    """Every "above 5.7" or "65 or older", and the question without them."""
    found, rest = [], question
    for pattern in (_OR_MORE, _LIMIT):
        for m in pattern.finditer(rest):
            before, after = question[:m.start()], question[m.end():]
            if pattern is _OR_MORE:
                op = ">=" if m["more"] else "<="
                age = bool(re.search(r"older|younger|years?", m[0], re.IGNORECASE)) or None
            else:
                op = next(op for i, (op, _) in enumerate(_OPS) if m[f"op{i}"])
                age = re.search(r"older|younger", m[0], re.IGNORECASE) is not None or None
            if _OTHER_AFTER.search(before) or _OTHER_THEN.match(after):
                age = False
            elif _AGE_AFTER.search(before) or _AGE_THEN.match(after):
                age = True
            found.append(_Limit(m.start(), op, float(m["number"]), age))
        rest = pattern.sub(lambda m: "|" * len(m[0]), rest)
    return sorted(found), rest


def _ages(question: str, limits: list[_Limit]) -> dict:
    ages = {}
    if between := _BETWEEN.search(question):
        ages = {"min_age_at_first_drug": int(between[1]), "max_age_at_first_drug": int(between[2])}
    elif re.search(r"\badults?\b", question, re.IGNORECASE):
        ages["min_age_at_first_drug"] = 18
    for limit in limits:
        if limit.age is not False and limit.value == int(limit.value):
            key = "min_age_at_first_drug" if limit.op[0] == ">" else "max_age_at_first_drug"
            ages[key] = int(limit.value) + {">": 1, "<": -1}.get(limit.op, 0)
    return ages
