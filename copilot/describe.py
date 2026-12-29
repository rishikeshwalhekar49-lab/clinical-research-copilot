"""Put a filter spec into words, and spot parts of a question it leaves out. No AI involved, so what
the user confirms is exactly what will be counted."""
from __future__ import annotations

import re

from .agents import terms_in
from .vocab import Vocabulary, plain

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
    """Terms and numbers written in the question that no spec uses. A model may drop them without saying so."""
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
    return missing
