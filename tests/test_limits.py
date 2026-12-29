"""Daily limits, and the history of what each user was told."""
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from copilot import guard_state
from copilot.flow import Copilot
from copilot.guard import GuardedQueryService
from copilot.guard_state import GuardState
from copilot.limits import Limits
from tests.clinic import DIABETES, HYPERTENSION, build_store
from tests.fake_groq import FakeGroq, error, says
from tests.test_flow import ON_METFORMIN, spec, specs

METFORMIN, LISINOPRIL, SMALL = {"drug": "metformin"}, {"drug": "lisinopril"}, {"drug": "metformin", "min_age_at_first_drug": 70}
OBJECTS = says({"verdicts": [{"why": "singles someone out", "concern": "narrowing"}]})


def tomorrow():
    now = guard_state._now
    return patch.object(guard_state, "_now", lambda shift=timedelta(): now(shift + timedelta(days=1, minutes=1)))


class LimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard_file = Path(folder.name) / "guard.db"

    def open(self, limits=Limits(), **replies):
        self.service = GuardedQueryService(self.store, self.guard_file, limits=limits)
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(**replies)
        self.copilot = Copilot(self.service, self.fake.llm)
        return self.service

    # ---------------------------------------------------------- counts
    def test_the_count_limit(self):
        service = self.open(Limits(counts=2))
        self.assertTrue(service.count(METFORMIN, "ana")["ok"])
        self.assertEqual(service.count(SMALL, "ana")["code"], "small_count")
        self.assertEqual(service.count(LISINOPRIL, "ana")["code"], "daily_limit", "a refusal uses up the limit too")
        self.assertEqual(service.check(LISINOPRIL, "ana")["code"], "daily_limit")
        self.assertEqual(service.count(METFORMIN, "ana")["count"], 43, "an answer they already have stays available")
        self.assertTrue(service.count(LISINOPRIL, "bob")["ok"], "limits are per user")
        self.assertEqual(self.open(Limits(counts=2)).count(LISINOPRIL, "ana")["code"], "daily_limit", "a restart changes nothing")
        with tomorrow():
            self.assertTrue(self.service.count(LISINOPRIL, "ana")["ok"])

    def test_asking_again_uses_up_nothing(self):
        service = self.open(Limits(counts=2))
        for _ in range(5):
            service.count(METFORMIN, "ana")
            service.count({"drug": " Metformin "}, "ana")
        self.assertEqual(service.state.groups_today("ana"), 1)

    def test_simultaneous_counts_cannot_pass_the_limit(self):
        service = self.open(Limits(counts=1))
        other = GuardedQueryService(self.store, self.guard_file, limits=Limits(counts=1))      # a second server
        self.addCleanup(other.close)
        specs, results, go = [METFORMIN, LISINOPRIL, {"condition": HYPERTENSION}, {"gender": "F"}] * 2, [], threading.Barrier(8)

        def ask(i):
            go.wait()
            results.append(([service, other][i % 2].count(specs[i], "ana"), specs[i]))
        threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(len(results), 8)
        self.assertEqual(len({str(s) for r, s in results if r["ok"]}), 1)

    def test_the_limit_never_allows_what_the_guard_refuses(self):
        self.open(Limits(counts=1000)).count(METFORMIN, "ana")
        self.assertEqual(self.service.count({**METFORMIN, "max_age_at_first_drug": 70}, "ana")["code"], "too_close")

    # ---------------------------------------------------------- AI
    def take(self, user, times, limits):
        return [self.service.state.take_ai(user, limits) is None for _ in range(times)].count(True)

    def test_the_ai_limits(self):
        limits = Limits(ai=6, ai_everyone=14, ai_kept=4, ai_few=2)
        state = self.open().state
        self.assertEqual(self.take("ana", 10, limits), 6)
        self.assertRegex(state.take_ai("ana", limits), "your 6 AI questions")
        self.assertEqual(self.take("bob", 10, limits), 4, "4 are kept for others once 10 of 14 are used")
        self.assertRegex(state.take_ai("bob", limits), "kept for visitors who asked less")
        self.assertEqual([self.take(user, 5, limits) for user in ("cy", "dee", "eve")], [2, 2, 0])
        self.assertRegex(state.take_ai("eve", limits), "allowance is used up")
        with tomorrow():
            self.assertEqual(state.ai_left("ana", limits)[0], 6)
            self.assertEqual(self.take("ana", 10, limits), 6)

    def test_what_is_left_is_what_can_be_used(self):
        limits = Limits(ai=6, ai_everyone=14, ai_kept=4, ai_few=2)
        for already in range(0, 7):
            for others in range(0, 15 - already):
                state = GuardState(":memory:", "x")
                now = guard_state._now()
                state._db.executemany("INSERT INTO ai_uses VALUES (?, ?)", [("ana", now)] * already + [("others", now)] * others)
                left = state.ai_left("ana", limits)[0]
                used = [state.take_ai("ana", limits) is None for _ in range(8)].count(True)
                state.close()
                self.assertEqual(left, used, (already, others))

    def test_a_question_over_the_limit_is_read_without_ai(self):
        self.open(Limits(ai=1), small=[ON_METFORMIN], big=[specs(spec(drug="metformin"))])
        self.assertIsNone(self.copilot.ask("ana", "c1", "Who took metformin?")["no_ai"])
        sent = len(self.fake.requests)
        asked = self.copilot.ask("ana", "c1", "Who took lisinopril?")
        self.assertIn("used your 1 AI questions", asked["no_ai"])
        done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
        self.assertEqual((done["counts"][0]["count"], done["reviewed_by"]), (15, "rules_ai_limit"))
        form = self.copilot.count("ana", {"condition": DIABETES})
        self.assertEqual(form["reviewed_by"], "rules_ai_limit")
        self.assertEqual(len(self.fake.requests), sent, "no AI may be used after the limit")

    def test_one_question_uses_one_ai_question(self):
        self.open(small=[ON_METFORMIN], big=[specs(spec(drug="metformin"))])
        asked = self.copilot.ask("ana", "c1", "Who took metformin?")
        self.copilot.reply("ana", "c1", asked["id"], {"run": True})
        self.assertEqual(len(self.fake.requests), 3)
        self.assertEqual(self.copilot.history("ana")["ai"], {"left": 24, "of": 25})

    def test_an_outage_uses_up_no_ai_question(self):
        self.open(Limits(ai=2), small=[ON_METFORMIN, error(500), error(500)], big=[specs(spec(drug="metformin"))], spare=[error(500)] * 2)
        self.copilot.ask("ana", "c1", "Who took metformin?")
        for question in ("Who took lisinopril?", "Who took metformin?"):      # fails, then is not even tried
            self.assertIn("busy", self.copilot.ask("ana", "c1", question)["no_ai"])
        self.assertEqual(self.copilot.history("ana")["ai"]["left"], 1)

    def test_the_guardian_is_asked_again_after_an_outage(self):
        """The other agents rest for a while. Skipping this one would skip a safeguard."""
        fine = says({"verdicts": [{"why": "fine", "concern": "none"}]})
        self.open(guard=[error(500)] * 2 + [fine], spare=[error(500)] * 2)
        self.copilot.count("ana", METFORMIN)
        self.assertEqual(self.copilot.count("ana", LISINOPRIL)["reviewed_by"], "rules_ai_down")
        self.fake.now += 1
        self.assertEqual(self.copilot.count("bob", LISINOPRIL)["reviewed_by"], "rules")
        self.assertEqual(self.copilot.count("bob", METFORMIN)["reviewed_by"], "rules_and_ai")

    # ---------------------------------------------------------- history
    def test_history_shows_what_was_told_and_by_whom(self):
        self.open(guard=[OBJECTS])
        self.copilot.count("ana", METFORMIN)
        self.copilot.count("ana", LISINOPRIL)
        self.copilot.count("ana", SMALL)
        self.copilot.count("ana", METFORMIN)
        shown = self.copilot.history("ana")
        self.assertEqual([(e["cohort"], e["outcome"], e["count"], e["checked_by"]) for e in shown["entries"]], [
            ("Patients who took metformin, aged 70 or older at the first dose", "small_count", None, "rules"),
            ("Patients who took lisinopril", "guardian", None, "rules_and_ai"),
            ("Patients who took metformin", "counted", 43, "rules")])        # nothing to compare the first one with
        self.assertEqual(shown["counts"], {"left": 57, "of": 60})
        self.assertEqual(self.copilot.history("bob")["entries"], [], "nobody sees another user's history")

    def test_history_holds_no_hidden_number(self):
        self.open()
        self.copilot.count("ana", {"condition": DIABETES, **SMALL})
        entry = self.copilot.history("ana")["entries"][0]
        self.assertEqual((entry["count"], entry["outcome"]), (None, "small_count"))
        self.assertNotIn("3", entry["reason"])

    def test_invalid_filters_and_reached_limits_are_not_history(self):
        service = self.open(Limits(counts=1))
        service.count({"drug": "no such drug"}, "ana")
        service.count(METFORMIN, "ana")
        service.count(LISINOPRIL, "ana")
        self.assertEqual([e["outcome"] for e in self.copilot.history("ana")["entries"]], ["counted"])

    def test_no_answer_if_the_history_cannot_be_written(self):
        service = self.open()
        with patch.object(service.state, "record", side_effect=OSError("disk full")), self.assertRaises(OSError):
            service.count(METFORMIN, "ana")
        self.assertEqual(service.state.history("ana"), [], "the answer and its entry are kept together or not at all")

    def test_another_request_that_fails_undoes_nothing(self):
        """All threads share one connection, so a write outside the lock would join someone else's transaction."""
        state = self.open().state
        state.take_ai("ana", Limits())
        inside, writes = threading.Event(), [
            lambda: state.record("ana", "{}", {"ok": False, "code": "guardian", "count": None, "reason": "x"}, "rules_and_ai"),
            lambda: state.give_back_ai("ana")]

        def fails():
            with self.assertRaises(OSError), state.exclusive():
                inside.set()
                time.sleep(0.2)
                raise OSError("disk full")
        threads = [threading.Thread(target=fails)] + [threading.Thread(target=write) for write in writes]
        threads[0].start(), inside.wait(), [t.start() for t in threads[1:]], [t.join() for t in threads]
        self.assertEqual((len(state.decisions("ana", 9)), state.ai_left("ana", Limits())[0]), (1, 25))

    def test_settings(self):
        with patch.dict("os.environ", {"LIMIT_COUNTS": "7", "LIMIT_AI_KEPT": " 3 ", "LIMIT_AI": ""}):
            self.assertEqual(Limits.from_env(), Limits(counts=7, ai_kept=3))
