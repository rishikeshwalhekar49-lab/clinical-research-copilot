"""The LangGraph flow for one question:

plan (AI) -> look up terms -> [ask the user which term] -> write filters (AI) -> ask the user to confirm
-> Guardian review (rules, then AI) -> count -> work out percentages and differences (code)

If the AI is down or used up, code reads the question instead (fallback.py), or takes the filters saved for an example
question (examples.py), and goes straight to the confirmation.

Nothing is counted before the user confirms, and what runs is exactly what was shown to them.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from cdp.query import QueryError, spec_key

from . import agents, compare, examples, fallback
from .describe import describe, exclusions, left_out, order_is_counted
from .guard import GuardedQueryService
from .guardian import Guardian
from .llm import LLM, LLMBadAnswer, LLMUnavailable
from .models import asks_for_share, compares, genders_in, share_of_everyone
from .vocab import KINDS, Match

MAX_QUESTION = 500
MAX_OPTIONS = 8
HISTORY = 200       # rows on the privacy history page
EARLIER = 3         # how many confirmed counts of this chat the Planner sees, in words and without numbers

INDIVIDUAL = "I can only count groups of patients. I never show lists, records or details of single patients."
OTHER = ("I can only count patients by condition, drug, age at first dose, gender and lab result. "
         "For example: how many women with diabetes took metformin?")

WORKED_OUT = {"share", "percentage", "percent", "proportion", "fraction", "difference", "the difference"}     # not left out any more

Emit = Callable[[dict], None]        # receives every step of the trace as it happens


def _quiet(event: dict) -> None:
    pass


_LIMIT = re.compile(r"\s*(?:[<>=≥≤]|\b(?:above|over|under|below|at least|at most|(?:more|less|greater|higher|lower) than|of)\b|"
                    r"(?<=\s)\d).*$", re.IGNORECASE)


class State(TypedDict, total=False):
    user: str
    question: str
    earlier: list[str]          # kept for the whole chat; everything else is reset by each question
    plan: dict | None
    matches: list[list[dict]]   # per count: {"text", "kind", "codes", "sure"}
    specs: list[dict]
    of_everyone: bool           # the question asks for a share of all patients
    ai_allowed: bool            # this question was within the daily AI limits
    no_ai: str | None           # why the question was read without AI, if it was
    saved: bool                 # without AI, from the filters saved for an example question
    review: dict | None         # see Guardian.review
    outcome: dict | None
    trace: list[dict]


class UserError(ValueError):
    """Something the user can fix. The message is safe to show."""


class NotWaiting(UserError):
    """The reply is for a question that is no longer waiting for one."""


class Busy(UserError):
    """The previous question in this chat is still being worked on."""


class Copilot:
    def __init__(self, service: GuardedQueryService, llm: LLM, checkpointer=None):
        self.service, self.llm, self.vocabulary = service, llm, service.vocabulary
        self.guardian = Guardian(service, llm)
        self._attack = examples.ATTACK if self._valid([step.spec for step in examples.ATTACK]) else []
        self._busy: set[str] = set()
        self._lock = threading.Lock()
        graph = StateGraph(State)
        steps = [self._plan, self._look_up, self._choose, self._write_filters, self._confirm, self._review,
                 self._count]
        names = ["plan_question", "look_up", "choose", "write_filters", "confirm", "review", "count"]
        for name, step in zip(names, steps):
            graph.add_node(name, step)
        graph.add_edge(START, names[0])
        for name, following in zip(names, [*names[1:], END]):
            graph.add_conditional_edges(name, lambda state, to=following: END if state["outcome"] else
                                        "confirm" if to == "look_up" and state["specs"] else to,
                                        list({following, "confirm", END}))
        self.graph = graph.compile(checkpointer=checkpointer or InMemorySaver())

    # ---------------------------------------------------------- called by the app
    def ask(self, user: str, chat: str, question: str, emit: Emit = _quiet) -> dict:
        """Start a question. It replaces one that is still waiting in the same chat."""
        question = " ".join(question.split())
        if not 0 < len(question) <= MAX_QUESTION:
            raise UserError(f"Write a question of up to {MAX_QUESTION} characters.")
        with self._one_at_a_time(user, chat):
            return self._run(user, chat, {"user": user, "question": question, "plan": None, "matches": [],
                                          "specs": [], "of_everyone": False, "ai_allowed": True, "no_ai": None,
                                          "saved": False, "review": None, "outcome": None, "trace": []}, emit)

    def reply(self, user: str, chat: str, waiting_id: str, answer: dict, emit: Emit = _quiet) -> dict:
        """Answer the waiting question: {"codes": [...]}, {"run": True}, {"run": True, "specs": [...]} or {"cancel": True}."""
        with self._one_at_a_time(user, chat):
            waiting = self.graph.get_state(self._config(user, chat)).interrupts
            if not waiting or waiting[0].id != waiting_id:
                raise NotWaiting("This question is no longer waiting for an answer. Ask it again.")
            return self._run(user, chat, Command(resume=self._checked(waiting[0].value, answer)), emit)

    def count(self, user: str, spec: dict, emit: Emit = _quiet) -> dict:
        """Count one group from the plain form. Works without AI; when the AI is up, the Guardian reviews this too."""
        try:
            spec = self.service.validate(spec)
        except QueryError as error:
            raise UserError(str(error)) from None
        trace: list[dict] = []
        record = _recorder(trace, emit)
        review = self.guardian.review(user, [spec], None, record, lambda: self._ai_limit(user) is None)
        return {"status": "answered", "counts": self._decide(user, [spec], review, record), "reviewed_by": review["by"],
                "trace": trace}

    def attack(self, user: str, number: int, emit: Emit = _quiet) -> dict:
        """One step of the example attack. The rules alone decide, as they do for everything when the AI is down."""
        if not 0 <= number < len(self._attack):
            raise UserError("This attack has no such step.")
        step, trace = self._attack[number], []
        record = _recorder(trace, emit)
        review = {"refusals": [self.guardian.rules(user, step.spec, record)], "by": "rules"}
        [result] = self._decide(user, [step.spec], review, record, suggest=False)
        code = "ok" if result["ok"] else result["code"]
        has = {spec_key(spec) for spec in self.service.state.asked(user)}
        why = examples.explain(step, code, all(spec_key(self._attack[i].spec) in has for i in step.needs))
        return {"status": "answered", "counts": [result], "reviewed_by": "rules", "trace": trace,
                "attack": {"why": why, "next": None if code == "daily_limit" else self.attack_step(number + 1)}}

    def attack_step(self, number: int) -> dict | None:
        """What the page needs to offer a step. None after the last one, or if this data has no such groups."""
        if number >= len(self._attack):
            return None
        return {"step": number, "say": self._attack[number].say, "new_chat": self._attack[number].new_chat}

    def history(self, user: str) -> dict:
        """The privacy history page: what this user was told, and what is left of the daily limits."""
        limits, state = self.service.limits, self.service.state
        return {"entries": [{"cohort": describe(entry.pop("spec"), self.vocabulary), **entry}
                            for entry in state.decisions(user, HISTORY)],
                "counts": {"left": max(0, limits.counts - state.groups_today(user)), "of": limits.counts},
                "ai": {"left": state.ai_left(user, limits)[0], "of": limits.ai} if self.llm.client else None}

    def _ai_limit(self, user: str) -> str | None:
        return self.service.state.take_ai(user, self.service.limits) if self.llm.client else None

    def _valid(self, specs: list[dict]) -> list[dict]:
        """The filters, checked, or none if one of them does not fit this data."""
        try:
            return [self.service.validate(spec) for spec in specs]
        except QueryError:
            return []

    def _decide(self, user: str, specs: list[dict], review: dict, record, suggest: bool = True) -> list[dict]:
        """Refuse what the review refused, count the rest, then look for alternatives to whatever was refused."""
        results = []
        for spec, refused in zip(specs, review["refusals"]):
            started, result = time.monotonic(), refused
            if refused:
                self.service.record(spec, user, refused, review["by"])
            else:
                result = self.service.count(spec, user, review["by"])
                record({"agent": "query_service", "tool": "count", "outcome": "ok" if result["ok"] else result["code"],
                        "input": spec, "output": result, "ms": round((time.monotonic() - started) * 1000)})
            results.append({"cohort": describe(spec, self.vocabulary), "spec": spec, **result})
        for result in results:
            if not result["ok"]:
                result["suggestions"] = self.guardian.suggest(user, result["spec"], result) if suggest else []
        return results

    def _checked(self, asked: dict, answer: dict) -> dict:
        """The user's reply, reduced to what the waiting step expects."""
        if answer.get("cancel") is True:
            return {"cancel": True}
        if asked["status"] == "choose":
            codes = answer.get("codes")
            if not isinstance(codes, list) or len(codes) != len(asked["choices"]) or any(
                    code not in [o["code"] for o in choice["options"]] for code, choice in zip(codes, asked["choices"])):
                raise UserError("Pick one of the listed options for each term.")
            return {"codes": codes}
        if answer.get("run") is True:
            specs = answer.get("specs", [count["spec"] for count in asked["counts"]])
            if not isinstance(specs, list) or len(specs) != len(asked["counts"]):
                raise UserError(f"Send {len(asked['counts'])} sets of filters.")
            try:
                return {"specs": [self.service.validate(spec) for spec in specs]}
            except QueryError as error:
                raise UserError(str(error)) from None
        raise UserError("Confirm or cancel the counts.")

    @contextmanager
    def _one_at_a_time(self, user: str, chat: str):
        """A double click must not run a question twice, or replace it while it is being counted."""
        key = json.dumps([user, chat])
        with self._lock:
            if key in self._busy:
                raise Busy("Your previous question in this chat is still being worked on.")
            self._busy.add(key)
        try:
            yield
        finally:
            with self._lock:
                self._busy.discard(key)

    def _config(self, user: str, chat: str) -> dict:
        # The user is part of the key, so nobody can open or confirm another user's chat.
        return {"configurable": {"thread_id": json.dumps([user, chat])}}

    def _run(self, user: str, chat: str, value, emit: Emit) -> dict:
        config = self._config(user, chat)
        for event in self.graph.stream(value, config, stream_mode="custom"):
            emit(event)
        state = self.graph.get_state(config)
        if waiting := state.interrupts:
            return {**waiting[0].value, "id": waiting[0].id, "trace": state.values["trace"]}
        return {**state.values["outcome"], "trace": state.values["trace"]}

    # ---------------------------------------------------------- steps
    def _plan(self, state: State) -> dict:
        trace = list(state["trace"])
        if limit := self._ai_limit(state["user"]):
            return {**self._without_ai(state, trace, limit), "ai_allowed": False}
        try:
            plan = agents.plan(self.llm, state["question"], state.get("earlier", [])[-EARLIER:],
                               _recorder(trace), self._same)
        except (LLMUnavailable, LLMBadAnswer) as error:
            if isinstance(error, LLMUnavailable):
                self.service.state.give_back_ai(state["user"])
            return self._without_ai(state, trace, _why(error))
        outcome = None if plan.request == "count" else \
            {"status": "declined", "message": INDIVIDUAL if plan.request == "individual" else OTHER}
        return {"trace": trace, "plan": plan.model_dump(), "outcome": outcome}

    def _look_up(self, state: State) -> dict:
        started, matches, problems = time.monotonic(), [], []
        # Checked in code too: when an AI misses a "never", the count is of exactly the wrong patients.
        excluded = _words(" ".join([*exclusions(state["question"]),
                                    *(part for part in state["plan"]["cannot_express"] if exclusions(part))]))
        steps = self._one_of_a_kind(state["question"], state["plan"]["steps"])
        # "What share of patients ...": all patients together need no count, their number is public.
        of_everyone = share_of_everyone(state["question"])
        if of_everyone:
            steps = [step for step in steps if step["terms"]]
            if not steps:
                return {"outcome": {"status": "cannot_count", "message": OTHER}}
        for step in steps:
            found = {}
            for term in step["terms"]:
                if term["kind"] in ("gender", "age"):       # the Query agent reads these from the question
                    continue
                if term["excluded"] or _words(term["text"]) & excluded:
                    problems.append(f"I can't leave patients out, so I can't count those who never had or took "
                                    f"\"{term['text']}\". Count the whole group, then the group with it, and compare.")
                    continue
                match = self._match(term)
                if not match.codes and self._is_lab_limit(term, step["terms"]):
                    continue
                if not match.codes:
                    problems.append(f"I can't count by \"{term['text']}\": it is not in this dataset, or too few "
                                    f"patients have it to show anything about them.")
                    continue
                other = found.setdefault(match.kind, {"text": term["text"], "kind": match.kind,
                                                      "codes": list(match.codes), "sure": match.sure})
                if other["codes"] != list(match.codes):
                    problems.append(f"One count can use only one {match.kind}, so \"{other['text']}\" and "
                                    f"\"{term['text']}\" can't be combined.")
            matches.append(list(found.values()))
        trace = list(state["trace"])
        _recorder(trace)({"agent": "vocabulary", "tool": "match_terms", "outcome": "problem" if problems else "ok",
                          "input": [step["terms"] for step in steps], "output": matches,
                          "ms": round((time.monotonic() - started) * 1000)})
        outcome = {"status": "cannot_count", "message": " ".join(dict.fromkeys(problems))} if problems else None
        return {"trace": trace, "plan": {**state["plan"], "steps": steps}, "matches": matches, "of_everyone": of_everyone,
                "outcome": outcome}

    def _same(self, term: dict) -> tuple:
        """Equal for terms that mean the same."""
        if term["kind"] == "gender" and len(genders := genders_in(term["text"])) == 1:
            return "gender", term["excluded"], *genders
        codes = self._match(term).codes if term["kind"] in KINDS else ()
        return term["kind"], term["excluded"], *(codes or [term["text"].lower()])

    def _match(self, term: dict) -> Match:
        match = self.vocabulary.match(term["kind"], term["text"])
        if not match.codes and term["kind"] == "lab":       # "HbA1c above 7": the number is not part of the name
            match = self.vocabulary.match("lab", _LIMIT.sub("", term["text"]))
        return match

    def _one_of_a_kind(self, question: str, steps: list[dict]) -> list[dict]:
        """"Do more patients take A or B?" is two counts, but the Planner sometimes puts both drugs in one."""
        if not compares(question):
            return steps
        split = []
        for step in steps:
            groups = [step]
            for kind in KINDS:
                rivals = {self._match(t).codes: t for t in step["terms"] if t["kind"] == kind and not t["excluded"]}
                if len(rivals) > 1:
                    groups = [{**group, "terms": [t for t in group["terms"] if t["kind"] != kind or t["excluded"]] + [rival]}
                              for group in groups for rival in rivals.values()]
            split += groups
        return split if len(split) <= agents.MAX_COUNTS else steps

    def _is_lab_limit(self, term: dict, terms: list[dict]) -> bool:
        """Is this "condition" a lab limit, like "a blood pressure over 140", and is that lab listed as well?"""
        if term["kind"] != "condition" or _LIMIT.sub("", term["text"]) == term["text"]:
            return False
        labs = [self._match(other) for other in terms if other["kind"] == "lab"]
        said = list(self.vocabulary.mentions(term["text"]).values())
        return len(said) == 1 and said[0].kind == "lab" and said[0].codes in [lab.codes for lab in labs]

    def _choose(self, state: State) -> dict:
        unsure = {(m["kind"], tuple(m["codes"])): m for found in state["matches"] for m in found if not m["sure"]}
        if not unsure:
            return {}
        answer = interrupt({"status": "choose", "choices": [
            {"text": m["text"], "kind": m["kind"], "more": len(m["codes"]) > MAX_OPTIONS,
             "options": [{"code": c, "label": self.vocabulary.shown(m["kind"], c)} for c in m["codes"][:MAX_OPTIONS]]}
            for m in unsure.values()]})
        if answer.get("cancel"):
            return {"outcome": {"status": "cancelled"}}
        picked = dict(zip(unsure, answer["codes"]))
        return {"matches": [[{**m, "codes": [picked.get((m["kind"], tuple(m["codes"])), m["codes"][0])], "sure": True}
                             for m in found] for found in state["matches"]]}

    def _write_filters(self, state: State) -> dict:
        trace = list(state["trace"])
        counts = [{"question": step["question"],
                   "terms": [{"kind": m["kind"], "code": m["codes"][0], "said": m["text"],
                              "label": self.vocabulary.label(m["kind"], m["codes"][0])} for m in found],
                   "also": [agents.NOT * term["excluded"] + term["text"] for term in step["terms"]
                            if term["kind"] in ("gender", "age")]}
                  for step, found in zip(state["plan"]["steps"], state["matches"])]
        try:
            specs = agents.write_specs(self.llm, state["question"], counts, self.service.validate,
                                       _recorder(trace))
        except (LLMUnavailable, LLMBadAnswer) as error:
            return self._without_ai(state, trace, _why(error))
        return {"trace": trace, "specs": specs}

    def _without_ai(self, state: State, trace: list[dict], why: str) -> dict:
        started, unread = time.monotonic(), []
        specs = saved = self._valid(examples.saved_filters(state["question"]))
        if not saved and (reading := fallback.read(state["question"], self.vocabulary)):
            specs, unread = self._valid(reading.specs), reading.unread
        _recorder(trace)({"agent": "fallback", "tool": "saved_filters" if saved else "read_question",
                          "outcome": "ok" if specs else "not_understood",
                          "input": {"question": state["question"], "why_no_ai": why},
                          "output": {"specs": specs, "not_used": unread} if specs else None,
                          "ms": round((time.monotonic() - started) * 1000)})
        if specs:
            return {"trace": trace, "specs": specs, "no_ai": why, "saved": bool(saved), "plan": {"cannot_express": unread}}
        return {"trace": trace, "outcome": {"status": "no_ai", "message": (
            f"The AI can't read this right now: {why}. Reading it without AI didn't work either, so please set the "
            f"filters yourself.")}}

    def _notes(self, state: State) -> dict:
        """What the user has to know about how the question was read, before they confirm and in the report."""
        ignored = [part for part in dict.fromkeys(state["plan"]["cannot_express"])
                   if part.strip(" \"'").lower() != "or"        # see left_out
                   and not order_is_counted(part, state["question"], state["specs"], self.vocabulary)]
        ignored += [part for part in left_out(state["question"], state["specs"], self.vocabulary)
                    if not any(part.lower() in said.lower() for said in ignored)]
        links, share = self._links(state), asks_for_share(state["question"])
        if share or links.shares or links.difference:
            ignored = [part for part in ignored if part.strip(" \"'?.").lower() not in WORKED_OUT and not asks_for_share(part)]
        if share and not links.shares:
            ignored.append("the percentage")
        leaves_out = [part for part in exclusions(state["question"])
                      if not any(part.lower() in said.lower() or said.lower() in part.lower() for said in ignored)]
        return {"ignored": ignored, "leaves_out": leaves_out, "no_ai": state["no_ai"], "saved": state["saved"]}

    def _links(self, state: State) -> compare.Links:
        return compare.links(state["specs"], state["question"], state["of_everyone"])

    def _confirm(self, state: State) -> dict:
        answer = interrupt({"status": "confirm", **self._notes(state), "also": compare.announce(self._links(state), self.service.total),
                            "counts": [{"cohort": describe(spec, self.vocabulary), "spec": spec} for spec in state["specs"]]})
        if answer.get("cancel"):
            return {"outcome": {"status": "cancelled"}}
        return {"specs": answer["specs"]}

    def _review(self, state: State) -> dict:
        trace = list(state["trace"])
        review = self.guardian.review(state["user"], state["specs"], state["question"], _recorder(trace),
                                      lambda: state["ai_allowed"])
        return {"trace": trace, "review": review}

    def _count(self, state: State) -> dict:
        trace = list(state["trace"])
        counts = self._decide(state["user"], state["specs"], state["review"], _recorder(trace))
        difference = self._work_out(state, counts, _recorder(trace))
        return {"trace": trace, "outcome": {"status": "answered", "counts": counts, "difference": difference,
                                            "reviewed_by": state["review"]["by"], **self._notes(state)},
                "earlier": [*state.get("earlier", []), *(c["cohort"] for c in counts)][-EARLIER:]}


    def _work_out(self, state: State, counts: list[dict], record: Emit) -> dict | None:
        links, specs, started = self._links(state), state["specs"], time.monotonic()
        if not links.shares and not links.difference:
            return None
        difference = compare.work_out(links, counts, self.service.total, self.service.k, lambda whole, part: self.service.rest(
            state["user"], {} if whole is None else specs[whole], specs[part]))
        shares = [count["share"] for count in counts if "share" in count]
        shown = [share["percent"] for share in shares] + ([difference["number"]] if difference else [])
        record({"agent": "calculator", "tool": "compare", "outcome": "ok" if any(number is not None for number in shown) else "hidden",
                "input": {"counts": [count["count"] for count in counts], "all_patients": self.service.total},
                "output": {"shares": shares, "difference": difference}, "ms": round((time.monotonic() - started) * 1000)})
        return difference


def _recorder(trace: list[dict], emit: Emit | None = None) -> Emit:
    """Keep each finished step in the trace and send it out live. "started" is only sent, not kept."""
    emit = emit or get_stream_writer()

    def record(event: dict) -> None:
        if event["outcome"] != "started":
            trace.append(event)
        emit(event)

    return record


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w{4,}", text.lower()))


def _why(error: Exception) -> str:
    return str(error) if isinstance(error, LLMUnavailable) else "the AI could not turn this question into filters"
