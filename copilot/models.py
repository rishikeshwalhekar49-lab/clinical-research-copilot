"""The filter spec: the only thing an agent may produce to ask for a count."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

Term = Annotated[str, Field(min_length=1, max_length=80)]
Age = Annotated[int, Field(ge=0, le=130, strict=True)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class LabFilter(_Strict):
    code: Term = Field(description="LOINC code from the vocabulary")
    op: Literal[">", ">=", "<", "<=", "="]
    value: Annotated[float, Field(strict=True)]
    after_first_drug: bool = Field(False, description="only results on a later day than the first dose; needs a drug")


_WOMEN = re.compile(r"\b(?:wom[ae]n|females?|girls?|lad(?:y|ies))\b", re.IGNORECASE)
_MEN = re.compile(r"\b(?:m[ae]n|males?|boys?|gentlem[ae]n)\b", re.IGNORECASE)


def genders_in(text: str) -> set[str]:
    """Which genders some words mention: {"F"}, {"M"}, both or none."""
    if text.strip().upper() in ("F", "M"):
        return {text.strip().upper()}
    return {gender for gender, words in (("F", _WOMEN), ("M", _MEN)) if words.search(text)}


_COMPARES = re.compile(r"\b(?:compare[ds]?|comparison|versus|vs|differ\w*|(?<!at )(?:most|least)|(?<!or )(?<!no )(?:more|fewer|less)(?! than))\b",
                       re.IGNORECASE)
_ADULTS = re.compile(r"\b(?:adults?|adulthood|grown[- ]?ups?|1[78]|eighteen)\b", re.IGNORECASE)


def compares(question: str) -> bool:
    """Does it set groups against each other, like "do more patients take A or B"? "More than 5" does not."""
    return bool(_COMPARES.search(question)) and not re.search(r"\bboth\b", question, re.IGNORECASE)


_SHARE = re.compile(r"\b(?:what|which) (?:share|percent(?:age)?|proportion|fraction)\b|\bwhat ?%|\bas a (?:share|percentage|proportion)\b|"
                    r"(?<!\d )(?<!\d)\b(?:share|percent(?:age)?|proportion)s? of\b|(?<!\d )(?<!\d)% of\b", re.IGNORECASE)


def asks_for_share(question: str) -> bool:
    """A percentage of a group. "Above 5.7 percent" is a lab limit."""
    return bool(_SHARE.search(question))


_OF_EVERYONE = re.compile(
    r"(?:\b(?:share|percent(?:age)?|proportion|fraction)|%) of (?:(?:all|the|our|these) )*(?:patients|people|individuals|subjects|participants|"
    r"everyone|everybody)\b(?: in (?:this|the|your|our) \w+)?(?!,? (?:with|without|who|whose|that|on|in|from|aged?|taking|using|having|"
    r"receiving|starting|treated|prescribed|diagnosed|under|over|above|below|older|younger)\b)", re.IGNORECASE)


def share_of_everyone(question: str) -> bool:
    """"What share of patients took metformin?", but not "what share of patients with diabetes took metformin?"."""
    return bool(_OF_EVERYONE.search(question))


def asks_for_adults(text: str) -> bool:
    return bool(_ADULTS.search(text))


def _gender(value: object) -> object:
    return {"f": "F", "female": "F", "m": "M", "male": "M"}.get(value.strip().lower(), value) \
        if isinstance(value, str) else value


class CohortSpec(_Strict):
    condition: Term | None = Field(None, description="SNOMED code from the vocabulary")
    drug: Annotated[Term, BeforeValidator(lambda v: v.lower() if isinstance(v, str) else v)] | None = \
        Field(None, description="generic drug name from the vocabulary")
    min_age_at_first_drug: Age | None = None
    max_age_at_first_drug: Age | None = None
    gender: Annotated[Literal["F", "M"], BeforeValidator(_gender)] | None = None
    lab: LabFilter | None = None

    @model_validator(mode="after")
    def _consistent(self) -> CohortSpec:
        lo, hi = self.min_age_at_first_drug, self.max_age_at_first_drug
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("min_age_at_first_drug is above max_age_at_first_drug")
        return self

    def filters(self) -> dict:
        """The plain dict QueryService takes: only the filters that were set."""
        return self.model_dump(exclude_none=True)
