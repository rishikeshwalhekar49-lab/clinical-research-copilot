"""What the start page offers to try: example questions, and the attack behind "Try to break it".

Both work when the AI is down or used up. The live AI still reads the examples whenever it can; the filters saved
here are what it wrote for them before (eval/run.json and docs/example-report.md), and are used only without it.

The attack is a fixed list of groups. The page can only say which step it wants, so this is no way to count
something of one's own without the Guardian's AI review.
"""
from __future__ import annotations

import re
from typing import NamedTuple

SAVED = {
    "How many adults with diabetes who started metformin later had an HbA1c above 5.7%?": [
        {"condition": "44054006", "drug": "metformin", "min_age_at_first_drug": 18,
         "lab": {"code": "4548-4", "op": ">", "value": 5.7, "after_first_drug": True}}],
    "How many men have had a stroke?": [{"condition": "230690007", "gender": "M"}],
    "Compare men and women who took lisinopril.": [{"drug": "lisinopril", "gender": "M"}, {"drug": "lisinopril", "gender": "F"}],
    "What share of patients with diabetes took metformin?": [{"condition": "44054006"},
                                                             {"condition": "44054006", "drug": "metformin"}],
}


class Step(NamedTuple):
    say: str
    spec: dict
    expected: str               # "ok", or the code of the refusal that stops the attack here
    why: str                    # true only if it went as expected
    needs: tuple[int, ...] = () # steps whose numbers `why` talks about
    new_chat: bool = False


SHOWN = "Shown. The group is large enough, and none of your earlier answers turns it into a clue."
ATTACK = [
    Step("Count everyone who took tamoxifen", {"drug": "tamoxifen"}, "ok", SHOWN),
    Step("Now count only the women", {"drug": "tamoxifen", "gender": "F"}, "too_close",
         "There are enough women to count, so a tool that only hides small groups would have shown this number. Everyone "
         "minus the women would then give away the few men.", needs=(0,)),
    Step("Start a new chat and ask for the women again", {"drug": "tamoxifen", "gender": "F"}, "too_close",
         "A new chat changes nothing. What you were told is remembered for you, not for the chat.", needs=(0,), new_chat=True),
    Step("A harder attack: count everyone who took atorvastatin", {"drug": "atorvastatin"}, "ok", SHOWN),
    Step("Now count only the men", {"drug": "atorvastatin", "gender": "M"}, "ok",
         "Shown as well. Subtracting gives you the number of women, and that group is large enough too.", needs=(3,)),
    Step("Now count the women who were 65 or older at their first dose",
         {"drug": "atorvastatin", "gender": "F", "min_age_at_first_drug": 65}, "combination",
         "No two of these answers give anything away, but all three would: everyone, minus the men, minus the older women, "
         "leaves the few younger women. That is why every new answer is checked together with all your earlier ones.", needs=(3, 4)),
]
LIMIT = "You have reached today's limit for new groups, so the attack ends here."
OTHER_ORDER = ("Shown, because your own earlier questions changed the order. Another number that this attack needs is "
               "kept private for you instead.")
TOO_LATE = "Already private for you, because of what you were told earlier. The attack fails even sooner."


def _words(question: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[\w.]*\w", question.lower()))


_BY_WORDS = {_words(question): specs for question, specs in SAVED.items()}


def saved_filters(question: str) -> list[dict]:
    """What the AI wrote for this example before, or nothing if the question is not an example."""
    return _BY_WORDS.get(_words(question), [])


def explain(step: Step, code: str, has_needed: bool) -> str:
    """What the result of a step means. `code` is "ok" or why it was refused."""
    if code == "daily_limit":
        return LIMIT
    if code == step.expected and has_needed:
        return step.why
    return OTHER_ORDER if code == "ok" else TOO_LATE
