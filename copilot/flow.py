"""The LangGraph flow for one question:

plan (AI) -> look up terms -> [ask the user which term] -> write filters (AI) -> ask the user to confirm -> count

Nothing is counted before the user confirms, and what runs is exactly what was shown to them.
"""
from __future__ import annotations

import json
import time
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import agents
from .describe import describe, left_out
from .guard import GuardedQueryService
from .llm import LLM, LLMBadAnswer, LLMUnavailable

MAX_QUESTION = 500
MAX_OPTIONS = 8
EARLIER = 3         # how many confirmed counts of this chat the Planner sees, in words and without numbers

INDIVIDUAL = "I can only count groups of patients. I never show lists, records or details of single patients."
OTHER = ("I can only count patients by condition, drug, age at first dose, gender and lab result. "
         "For example: how many women with diabetes took metformin?")


class State(TypedDict, total=False):
    user: str
    question: str
    earlier: list[str]          # kept for the whole chat; everything else is reset by each question
    plan: dict | None
    matches: list[list[dict]]   # per count: {"text", "kind", "codes", "sure"}
    specs: list[dict]
    labels: list[str | None]    # None once the user has edited that count
    outcome: dict | None
    trace: list[dict]


class NotWaiting(ValueError):
    """The reply is for a question that is no longer waiting for one."""


class Copilot:
    def __init__(self, service: GuardedQueryService, llm: LLM, checkpointer=None):
        self.service, self.llm, self.vocabulary = service, llm, service.vocabulary
        graph = StateGraph(State)
        steps = [self._plan, self._look_up, self._choose, self._write_filters, self._confirm, self._count]
        names = ["plan_question", "look_up", "choose", "write_filters", "confirm", "count"]
        for name, step in zip(names, steps):
            graph.add_node(name, step)
        graph.add_edge(START, names[0])
        for name, following in zip(names, [*names[1:], END]):
            graph.add_conditional_edges(name, lambda state, to=following: END if state["outcome"] else to,
                                        list({following, END}))
        self.graph = graph.compile(checkpointer=checkpointer or InMemorySaver())

    # ---------------------------------------------------------- called by the app
    def ask(self, user: str, chat: str, question: str) -> dict:
        """Start a question. It replaces one that is still waiting in the same chat."""
        question = " ".join(question.split())
        if not 0 < len(question) <= MAX_QUESTION:
            raise ValueError(f"a question must have 1 to {MAX_QUESTION} characters")
        return self._run(user, chat, {"user": user, "question": question, "plan": None, "matches": [], "specs": [],
                                      "labels": [], "outcome": None, "trace": []})

    def reply(self, user: str, chat: str, waiting_id: str, answer: dict) -> dict:
        """Answer the waiting question: {"codes": [...]}, {"run": True}, {"run": True, "specs": [...]} or {"cancel": True}."""
        waiting = self.graph.get_state(self._config(user, chat)).interrupts
        if not waiting or waiting[0].id != waiting_id:
            raise NotWaiting("this question is no longer waiting for an answer")
        asked = waiting[0].value
        if answer.get("cancel") is True:
            clean = {"cancel": True}
        elif asked["status"] == "choose":
            codes = answer.get("codes")
            if not isinstance(codes, list) or len(codes) != len(asked["choices"]) or any(
                    code not in [o["code"] for o in choice["options"]] for code, choice in zip(codes, asked["choices"])):
                raise ValueError("pick one of the listed options for each term")
            clean = {"codes": codes}
        elif answer.get("run") is True:
            specs = answer.get("specs", [count["spec"] for count in asked["counts"]])
            if not isinstance(specs, list) or len(specs) != len(asked["counts"]):
                raise ValueError(f"expected {len(asked['counts'])} filter specs")
            clean = {"specs": [self.service.validate(spec) for spec in specs]}
        else:
            raise ValueError("confirm or cancel the counts")
        return self._run(user, chat, Command(resume=clean))

    def _config(self, user: str, chat: str) -> dict:
        # The user is part of the key, so nobody can open or confirm another user's chat.
        return {"configurable": {"thread_id": json.dumps([user, chat])}}

    def _run(self, user: str, chat: str, value) -> dict:
        state = self.graph.invoke(value, self._config(user, chat))
        if waiting := state.get("__interrupt__"):
            return {**waiting[0].value, "id": waiting[0].id, "trace": state["trace"]}
        return {**state["outcome"], "trace": state["trace"]}

    # ---------------------------------------------------------- steps
    def _plan(self, state: State) -> dict:
        trace = list(state["trace"])
        try:
            plan = agents.plan(self.llm, state["question"], state.get("earlier", [])[-EARLIER:], trace.append)
        except (LLMUnavailable, LLMBadAnswer) as error:
            return {"trace": trace, "outcome": _no_ai(error)}
        outcome = None if plan.request == "count" else \
            {"status": "declined", "message": INDIVIDUAL if plan.request == "individual" else OTHER}
        return {"trace": trace, "plan": plan.model_dump(), "outcome": outcome}

    def _look_up(self, state: State) -> dict:
        started, matches, problems = time.monotonic(), [], []
        for step in state["plan"]["steps"]:
            found = {}
            for term in step["terms"]:
                match = self.vocabulary.match(term["kind"], term["text"])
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
        event = {"agent": "vocabulary", "outcome": "problem" if problems else "ok",
                 "input": [step["terms"] for step in state["plan"]["steps"]], "output": matches,
                 "ms": round((time.monotonic() - started) * 1000)}
        outcome = {"status": "cannot_count", "message": " ".join(dict.fromkeys(problems))} if problems else None
        return {"trace": [*state["trace"], event], "matches": matches, "outcome": outcome}

    def _choose(self, state: State) -> dict:
        unsure = {(m["kind"], tuple(m["codes"])): m for found in state["matches"] for m in found if not m["sure"]}
        if not unsure:
            return {}
        answer = interrupt({"status": "choose", "choices": [
            {"text": m["text"], "kind": m["kind"], "more": len(m["codes"]) > MAX_OPTIONS,
             "options": [{"code": c, "label": self.vocabulary.label(m["kind"], c)} for c in m["codes"][:MAX_OPTIONS]]}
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
                              "label": self.vocabulary.label(m["kind"], m["codes"][0])} for m in found]}
                  for step, found in zip(state["plan"]["steps"], state["matches"])]
        try:
            specs = agents.write_specs(self.llm, state["question"], counts, self.service.validate, trace.append)
        except (LLMUnavailable, LLMBadAnswer) as error:
            return {"trace": trace, "outcome": _no_ai(error)}
        return {"trace": trace, "specs": specs}

    def _confirm(self, state: State) -> dict:
        ignored = [*state["plan"]["cannot_express"], *left_out(state["question"], state["specs"], self.vocabulary)]
        answer = interrupt({"status": "confirm", "ignored": list(dict.fromkeys(ignored)), "counts": [
            {"label": step["label"], "cohort": describe(spec, self.vocabulary), "spec": spec}
            for step, spec in zip(state["plan"]["steps"], state["specs"])]})
        if answer.get("cancel"):
            return {"outcome": {"status": "cancelled"}}
        labels = [step["label"] if new == old else None
                  for step, old, new in zip(state["plan"]["steps"], state["specs"], answer["specs"])]
        return {"specs": answer["specs"], "labels": labels}

    def _count(self, state: State) -> dict:
        trace, counts = list(state["trace"]), []
        for label, spec in zip(state["labels"], state["specs"]):
            started, cohort = time.monotonic(), describe(spec, self.vocabulary)
            result = self.service.count(spec, state["user"])
            counts.append({"label": label or cohort, "cohort": cohort, "spec": spec, **result})
            trace.append({"agent": "query_service", "outcome": "ok" if result["ok"] else result["code"], "input": spec,
                          "output": result, "ms": round((time.monotonic() - started) * 1000)})
        return {"trace": trace, "outcome": {"status": "answered", "counts": counts},
                "earlier": [*state.get("earlier", []), *(c["cohort"] for c in counts)][-EARLIER:]}


def _no_ai(error: Exception) -> dict:
    """The app shows the plain form for these: counting never depends on the AI."""
    reason = str(error) if isinstance(error, LLMUnavailable) else "the AI could not turn this question into filters"
    return {"status": "no_ai", "message": f"I can't read free-text questions right now: {reason}."}
