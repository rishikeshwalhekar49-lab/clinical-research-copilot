"""The four guard holes found in the base, plus the behaviour the agents rely on."""
import math
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cdp.query import QueryService
from copilot import audit
from copilot.guard import GuardedQueryService
from tests import clinic

ON_METFORMIN = {"condition": clinic.DIABETES, "drug": "metformin"}
UNDER_41 = {**ON_METFORMIN, "max_age_at_first_drug": 40}
FROM_41_TO_70 = {**ON_METFORMIN, "min_age_at_first_drug": 41, "max_age_at_first_drug": 70}
UNDER_71 = {**ON_METFORMIN, "max_age_at_first_drug": 70}      # everyone except the 3 oldest


class GuardCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.store = clinic.build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / "guard.db"
        self.svc = self.service()

    def service(self):
        svc = GuardedQueryService(self.store, self.state)
        self.addCleanup(svc.close)
        return svc

    def assertRefused(self, result, code):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result.get("code"), code, result)
        self.assertIsNone(result.get("count"))


class HoleTests(GuardCase):
    def test_1_three_queries_cannot_isolate_three_people(self):
        self.assertEqual(self.svc.count(ON_METFORMIN, "eve")["count"], 43)
        self.assertEqual(self.svc.count(UNDER_41, "eve")["count"], 20)
        self.assertRefused(self.svc.count(FROM_41_TO_70, "eve"), "combination")

    def test_2_cannot_learn_that_everyone_shares_a_trait(self):
        self.assertEqual(self.svc.count(ON_METFORMIN, "eve")["count"], 43)
        all_women = self.svc.count({**ON_METFORMIN, "gender": "F"}, "eve")
        self.assertRefused(all_women, "too_close")
        # "nobody differs" and "3 people differ" must look the same, or the refusal itself leaks
        self.assertEqual(all_women, self.svc.count(UNDER_71, "eve"))

    def test_3_simultaneous_requests_cannot_both_pass(self):
        for make in (self.service, lambda: QueryService(self.store)):
            svc = make()
            gate, original = threading.Barrier(2), svc._history

            def slow_history(client):
                history = list(original(client))
                try:
                    gate.wait(timeout=0.5)     # hold both requests between "check" and "record"
                except threading.BrokenBarrierError:
                    pass
                return history

            svc._history = slow_history
            results = []
            threads = [threading.Thread(target=lambda s=s: results.append(svc.count(s, "eve")))
                       for s in (ON_METFORMIN, UNDER_71)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(sorted(r["ok"] for r in results), [False, True], type(svc).__name__)

    def test_3b_two_servers_sharing_one_guard_file(self):
        services, results = [self.service() for _ in range(4)], []
        start = threading.Barrier(8)

        def ask(i):
            start.wait()
            results.append(services[i % 4].count((ON_METFORMIN, UNDER_71)[i % 2], "eve"))

        threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(results), 8)
        self.assertEqual(len({r["count"] for r in results if r["ok"]}), 1, results)

    def test_4_unknown_terms_are_errors_the_agent_can_fix(self):
        for spec in ({"condition": "99999999"}, {"drug": "metfornin"}, {"drug": "%"}, {"drug": "metformi_"},
                     {"lab": {"code": "0000-0", "op": ">", "value": 1}}, {**ON_METFORMIN, "gender": "robot"}):
            self.assertRefused(self.svc.count(spec, "ann"), "invalid")

    def test_4b_a_rare_term_looks_exactly_like_an_unknown_one(self):
        rare = self.svc.count({"condition": clinic.RARE}, "eve")
        unknown = self.svc.count({"condition": "99999999"}, "eve")
        self.assertRefused(rare, "invalid")
        self.assertEqual(rare["reason"].replace(clinic.RARE, "X"), unknown["reason"].replace("99999999", "X"))
        self.assertNotIn("Rare thing", str(self.svc.vocabulary.terms("condition")))


class BehaviourTests(GuardCase):
    def test_refused_count_is_labelled_small(self):
        self.assertRefused(self.svc.count({**ON_METFORMIN, "min_age_at_first_drug": 71}, "eve"), "small_count")

    def test_same_question_can_be_asked_again(self):
        self.svc.count(ON_METFORMIN, "ann")
        reworded = {"drug": " Metformin ", "condition": clinic.DIABETES}
        self.assertEqual(self.svc.count(reworded, "ann"), {"ok": True, "count": 43})

    def test_everyday_gender_words_are_understood(self):
        self.assertEqual(self.svc.count({"gender": "female"}, "ann")["count"], 43)
        self.assertEqual(self.svc.count({"gender": "M"}, "ann")["count"], 15)

    def test_nonsense_numbers_are_rejected(self):
        for value in (math.nan, math.inf, True, "5.7"):
            spec = {"lab": {"code": "4548-4", "op": ">", "value": value}}
            self.assertRefused(self.svc.count(spec, "ann"), "invalid")
        swapped = {**ON_METFORMIN, "min_age_at_first_drug": 60, "max_age_at_first_drug": 20}
        self.assertRefused(self.svc.count(swapped, "ann"), "invalid")

    def test_identifying_filters_still_refused(self):
        result = self.svc.count({"patient_id": "x"}, "eve")
        self.assertRefused(result, "invalid")
        self.assertIn("individual-level", result["reason"])

    def test_dry_run_reveals_and_records_nothing(self):
        self.assertEqual(self.svc.check(ON_METFORMIN, "ann"), {"ok": True})
        self.assertEqual(self.svc.count(UNDER_71, "ann")["count"], 40)      # not blocked by the dry run
        self.assertRefused(self.svc.check(ON_METFORMIN, "ann"), "too_close")

    def test_refused_queries_are_not_held_against_the_user(self):
        self.svc.count({**ON_METFORMIN, "min_age_at_first_drug": 71}, "ann")
        self.assertTrue(self.svc.count(ON_METFORMIN, "ann")["ok"])

    def test_history_survives_a_restart_and_is_per_user(self):
        self.svc.count(ON_METFORMIN, "eve")
        self.svc.close()
        again = self.service()
        self.assertRefused(again.count(UNDER_71, "eve"), "too_close")
        self.assertEqual(again.count(UNDER_71, "ann")["count"], 40)

    def test_guard_file_from_another_store_is_rejected(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as other:
            store = clinic.build_store(Path(other), key=b"a-different-key")
            with self.assertRaisesRegex(RuntimeError, "different patient store"):
                GuardedQueryService(store, self.state)

    def test_refuses_honestly_when_safety_cannot_be_proven(self):
        for spec in (ON_METFORMIN, UNDER_41):
            self.svc.count(spec, "eve")
        with mock.patch.object(audit, "MAX_WORK", 0):
            self.assertRefused(self.svc.count(FROM_41_TO_70, "eve"), "too_many_answers")

    def test_no_answer_if_it_cannot_be_recorded(self):
        def full_disk(*_):
            raise OSError("disk full")
        self.svc._remember = full_disk
        with self.assertRaises(OSError):
            self.svc.count(ON_METFORMIN, "ann")
        del self.svc._remember
        self.assertTrue(self.svc.count(UNDER_71, "ann")["ok"])     # rolled back, lock released


if __name__ == "__main__":
    unittest.main()
