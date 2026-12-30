"""Put a filter spec into words, and spot parts of a question it leaves out. No AI involved, so what
the user confirms is exactly what will be counted."""
from __future__ import annotations

import re

from .agents import terms_in
from .models import compares, genders_in
from .vocab import Vocabulary, plain, split_words

# "no more than 7" compares; it leaves nobody out.
_COMPARES = r"\b(?:no|not)\s+(?:more|less|fewer|greater|higher|lower|older|younger|above|below|over|under|later|earlier)\b"
_NEGATIONS = (r"\b(?:never|not|no|none|neither|nor|without|except|excluding|excludes?|excluded|minus|lacks?|lacking|free of|"
              r"other than|rather than|apart from|cannot|\w+n['’]t)\b(?:\s+[^\s,.;?!]+){0,3}")
_LIMIT_WORDS = {"more", "less", "fewer", "older", "younger", "above", "below", "over", "under", "higher", "lower", "greater",
                "later", "equal"}
_LATER = re.compile(r"\b(?:later|afterwards|then)\b(?!\s*(?:,|and\b))", re.IGNORECASE)
_ORDER = re.compile(r"\b(?:later|after|afterwards|then|since|following|while|before|earlier|until|during)\b", re.IGNORECASE)
_ORDER_ONLY = set("later afterwards then after start started starting had have who and they the".split())
_OPS = {">": "above", ">=": "at or above", "<": "below", "<=": "at or below", "=": "equal to"}


def describe(spec: dict, vocabulary: Vocabulary) -> str:
    text = {"F": "Female patients", "M": "Male patients"}.get(spec.get("gender"), "Patients")
    if "condition" in spec:
        text += f" with {plain(vocabulary.label('condition', spec['condition']))}"
    if "drug" in spec:
        text += f" who took {spec['drug']}"
        low, high = spec.get("min_age_at_first_drug"), spec.get("max_age_at_first_drug")
        if low is not None and high is not None:
            text += f", aged {low} to {high} at the first dose"
        elif low is not None:
            text += f", aged {low} or older at the first dose"
        elif high is not None:
            text += f", aged {high} or younger at the first dose"
    if "lab" in spec:
        lab = spec["lab"]
        label = vocabulary.label("lab", lab["code"])
        unit = label[len(plain(label)):].strip(" ()")
        when = "on a later day than the first dose" if lab.get("after_first_drug") else "at any time"
        text += f", with {plain(label)} {_OPS[lab['op']]} {lab['value']:.10g} {unit} {when}"
    return text


def left_out(question: str, specs: list[dict], vocabulary: Vocabulary) -> list[str]:
    """Terms, numbers, "women", "men", "adults" and "or" in the question that no spec uses. A model may drop them silently."""
    used = {item for spec in specs for item in terms_in(spec).items()}
    mentions = vocabulary.mentions(question)
    missing = [", ".join(sorted({plain(vocabulary.label(m.kind, c)) for c in m.codes})) for m in mentions.values()
               if m.codes and not used & {(m.kind, code) for code in m.codes}]
    # "over 65" becomes a minimum of 66, so an age may be off by one.
    ages = {float(v + d) for spec in specs for key, v in spec.items() if key.endswith("_at_first_drug") for d in (-1, 0, 1)}
    values = {float(spec["lab"]["value"]) for spec in specs if "lab" in spec}
    # Numbers that are part of a term, like "type 2 diabetes", are not filters.
    in_terms = {word for phrase in mentions for word in phrase.split()}
    for number in re.findall(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?(?![\w])", question):
        if float(number.replace(",", "")) not in ages | values and number not in in_terms:
            missing.append(number)
    wanted = re.sub(_NEGATIONS, " ", question, flags=re.IGNORECASE)     # "excluding men" is not about men
    genders, filtered = genders_in(wanted), {spec.get("gender") for spec in specs}
    if genders and not (len(genders) == 2 and filtered == {None}):      # "men and women" together is everyone
        missing += [{"F": "women", "M": "men"}[gender] for gender in sorted(genders - filtered)]
    if re.search(r"\badults?\b", wanted, re.IGNORECASE) and not any(
            spec.get("min_age_at_first_drug", 0) >= 18 for spec in specs):
        missing.append("adults")
    if _either(question) and not compares(question):
        missing.append('"or" (each group is counted on its own, and a patient can be in both)' if len(specs) > 1 else
                       '"or" (patients have to fit the whole description)')
    return missing


def order_is_counted(part: str, question: str, specs: list[dict], vocabulary: Vocabulary) -> bool:
    """Whether a part the Planner could not place, like "started later", is just the "later" in "took metformin, later had
    an HbA1c above 7", and the filters do count it. In doubt False: a note too many is better than one too few."""
    labs, later = [spec["lab"] for spec in specs if "lab" in spec], _LATER.search(question)
    if not labs or not all(lab.get("after_first_drug") for lab in labs) or not later or len(_ORDER.findall(question)) != 1:
        return False
    before, after = question[:later.start()], vocabulary.mentions(question[later.end():])
    text, drugs = " ".join(split_words(before)), vocabulary.mentions(before)
    last = max(drugs, key=text.rfind, default=None)
    # The drug has to stand right before "later" and only the lab after it. Else the order may be about something else.
    if last is None or drugs[last].kind != "drug" or {match.kind for match in after.values()} != {"lab"}:
        return False
    words = set(re.findall(r"\w+", part.lower()))
    return bool(_ORDER.search(part)) and words <= _ORDER_ONLY | set(last.split()) | {w for phrase in after for w in phrase.split()}


def _either(question: str) -> bool:
    """"Metformin or lisinopril", but not a limit like "7 or more", and not "men or women", which is everyone."""
    return any(after.lower() not in _LIMIT_WORDS and len(genders_in(f"{before} {after}")) < 2
               for before, after in re.findall(r"(\S+)\s+or\s+(\w+)", question, re.IGNORECASE))


def exclusions(question: str) -> list[str]:
    """Where a question asks to leave patients out, such as "never took metformin". Filters can only add conditions,
    so dropping such a word counts the opposite group."""
    return [found.group() for found in re.finditer(_NEGATIONS, re.sub(_COMPARES, " ", question), re.IGNORECASE)]
