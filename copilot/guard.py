"""QueryService plus the checks a public, multi-user deployment needs. Rules only, no LLM.

Added on top of cdp: a strict spec, a vocabulary that hides rare terms, history per user in SQLite,
and the multi-query audit. Every check can only refuse; none can allow what cdp refused.
"""
from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from cdp.query import K_MIN, QueryError, QueryService, refusal, spec_key

from .audit import AuditLimit, isolates_small_group
from .guard_state import GuardState, store_fingerprint
from .limits import Limits
from .models import CohortSpec
from .vocab import Vocabulary


class GuardedQueryService(QueryService):
    def __init__(self, db_path: Path | str, state_path: Path | str, k: int = K_MIN,
                 limits: Limits = Limits(), log=None):
        super().__init__(db_path, k=k, audit=False)
        self.limits = limits
        try:
            self.vocabulary = Vocabulary.from_store(self.db, k)
            self.state = GuardState(state_path, store_fingerprint(self.db), log)
        except BaseException:
            super().close()
            raise

    def close(self) -> None:
        self.state.close()
        super().close()

    def validate(self, spec: dict) -> dict:
        super().validate(spec)
        try:
            spec = CohortSpec.model_validate(spec).filters()
        except ValidationError as e:
            raise QueryError("; ".join(f"{'.'.join(map(str, err['loc'])) or 'spec'}: {err['msg']}"
                                       for err in e.errors())) from None
        if not spec:
            raise QueryError("a query needs at least one filter")
        if problem := self.vocabulary.problem(spec):
            raise QueryError(problem)
        return spec

    def check(self, spec: dict, client: str = "default") -> dict:
        return self._vetoed(spec, client) or self._over_limit(spec, client) or super().check(spec, client)

    def count(self, spec: dict, client: str = "default", checked_by: str = "rules") -> dict:
        with self.state.exclusive():        # the answer, its place in the history and the limit belong together
            result = self._vetoed(spec, client) or self._over_limit(spec, client) or super().count(spec, client)
            self.record(spec, client, result, checked_by)
            return result

    def record(self, spec: dict, client: str, result: dict, checked_by: str) -> None:
        """Keep what the user was told. Refusals count towards the limit too: they also say something about the data."""
        if result["ok"] or result["code"] not in ("invalid", "daily_limit"):
            self.state.record(client, spec_key(self.validate(spec)), result, checked_by)

    def veto(self, spec: dict, client: str, reason: str) -> dict:
        """Refuse a question to this user from now on, however it is asked again. There is no way to undo it."""
        self.state.veto(client, spec_key(self.validate(spec)), reason)
        return refusal("guardian", reason)

    def _vetoed(self, spec, client) -> dict | None:
        try:
            reason = self.state.vetoed(client, spec_key(self.validate(spec)))
        except QueryError:
            return None         # the rules report what is wrong with it
        return refusal("guardian", f"this count was refused to you earlier: {reason}") if reason else None

    def _over_limit(self, spec, client) -> dict | None:
        try:
            key = spec_key(self.validate(spec))
        except QueryError:
            return None
        if self.state.groups_today(client) < self.limits.counts or key in map(spec_key, self.state.asked(client)):
            return None         # an answer the user already has says nothing new
        return refusal("daily_limit", f"you have asked about {self.limits.counts} different groups in the last 24 hours, "
                                      f"which is the limit; you can still see the counts you already have")

    def _exclusive(self):
        return self.state.exclusive()

    def _history(self, client):
        return self.state.history(client)

    def _remember(self, client, cohort, spec):
        self.state.remember(client, cohort, spec)

    def _refusal(self, spec, cohort, history):
        refused = super()._refusal(spec, cohort, history)
        if refused or self._already_answered(spec, cohort, history):
            return refused
        try:
            isolates = isolates_small_group([prev for prev, _ in history] + [cohort], self.k)
        except AuditLimit:
            return refusal("too_many_answers",
                           "you have so many overlapping answers that this one can no longer be proven safe")
        if isolates:
            return refusal("combination",
                           f"combined with your earlier answers, this count would reveal the size of a group of "
                           f"fewer than {self.k} patients")
        return None
