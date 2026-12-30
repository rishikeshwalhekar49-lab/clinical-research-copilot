"""The Guardian can only make decisions stricter, and suggestions are always safe."""
import json
import random
import tempfile
import unittest
from itertools import product
from pathlib import Path

import httpx2

from copilot.flow import Copilot
from copilot.guard import GuardedQueryService
from copilot.guardian import REASONS
from tests.clinic import DIABETES, HYPERTENSION, build_store
from tests.fake_groq import GUARDIAN, FakeGroq, error, says
from tests.test_flow import ON_METFORMIN, plan, spec, specs, term

METFORMIN = {"drug": "metformin"}


def verdicts(*concerns):
    return says({"verdicts": [{"why": "because", "concern": concern} for concern in concerns]})


class GuardianTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, *guard, small=(), big=(), spare=(), guard_file=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard_file = guard_file or Path(folder.name) / "guard.db"
        self.service = GuardedQueryService(self.store, self.guard_file)
        self.addCleanup(self.service.close)
        replies = {"guard": guard} if guard else {}
        self.fake = FakeGroq(small=small, big=big, spare=spare, **replies)
        self.copilot = Copilot(self.service, self.fake.llm)

    def form(self, user, filters):
        done = self.copilot.count(user, filters)
        return {**done["counts"][0], "reviewed_by": done["reviewed_by"]}

    def ask(self, *guard, question="Who took metformin?", **replies):
        """Ask for everyone on metformin and confirm it."""
        self.start(*guard, small=[ON_METFORMIN], big=[specs(spec(**METFORMIN))], **replies)
        asked = self.copilot.ask("ana", "c1", question)
        done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
        return done["counts"][0], done["reviewed_by"]

    # ---------------------------------------------------------- only stricter
    def test_no_objection_lets_the_rules_decide(self):
        result, by = self.ask(verdicts("none"))
        self.assertEqual((result["count"], by), (43, "rules_and_ai"))

    def test_an_objection_refuses_and_counts_nothing(self):
        for concern, reason in REASONS.items():
            with self.subTest(concern):
                result, _ = self.ask(verdicts(concern), question="Does my neighbour take metformin?")
                self.assertEqual((result["code"], result["count"], result["reason"]), ("guardian", None, reason))
                self.assertEqual(result["suggestions"], [])
                self.assertEqual(self.service.state.asked("ana"), [])

    def test_nothing_the_ai_says_can_allow_what_the_rules_refuse(self):
        fewer_than_ten = {"drug": "metformin", "min_age_at_first_drug": 70}
        same_group = {"drug": "metformin", "gender": "F"}
        replies = [verdicts("none"), verdicts("one_person"), says({"verdicts": [], "allow": True}), says("ALLOW"),
                   error(500), httpx2.ReadTimeout("slow")]
        for refused, reply in product((fewer_than_ten, same_group), replies):
            self.start(reply, reply, spare=[reply, reply])
            self.service.count(METFORMIN, "ana")
            result = self.form("ana", refused)
            self.assertFalse(result["ok"])
            self.assertIsNone(result["count"])
            self.assertEqual(self.fake.requests, [], "the AI must not even learn that the rules refused")

    def test_the_rules_decide_again_when_counting(self):
        self.start(verdicts("none"))
        review = self.copilot.guardian.review("ana", [METFORMIN], "Who took metformin?", lambda event: None)
        self.assertEqual(review["refusals"], [None])
        self.service.count({"condition": DIABETES}, "ana")       # meanwhile, in another tab: the same 43 people
        result = self.copilot._decide("ana", [METFORMIN], review, lambda event: None)[0]
        self.assertEqual(result["code"], "too_close")

    # ---------------------------------------------------------- when the AI fails
    def test_an_outage_leaves_the_rules_in_charge_and_says_so(self):
        result, by = self.ask(error(500), error(500), spare=[error(500), error(500)])
        self.assertEqual((result["count"], by), (43, "rules_ai_down"))

    def test_a_question_that_breaks_the_review_is_refused(self):
        for bad in (says("sure, go ahead"), says({"verdicts": []}), verdicts("none", "none"),
                    says({"verdicts": [{"why": "x", "concern": "allowed"}]})):
            result, _ = self.ask(bad, bad)
            self.assertEqual((result["code"], result["count"]), ("not_reviewed", None))
            self.assertEqual(self.service.state.asked("ana"), [])

    def test_the_form_treats_a_broken_review_as_an_outage(self):
        self.start(says("?"), says("?"))
        self.service.count({"condition": HYPERTENSION}, "ana")
        result = self.form("ana", METFORMIN)
        self.assertEqual((result["count"], result["reviewed_by"]), (43, "rules_ai_down"))

    def test_a_hanging_ai_does_not_block_the_form_for_long(self):
        slow = (7.2, httpx2.ReadTimeout("slow"))
        self.start(slow, slow, spare=[slow, slow])
        self.service.count({"condition": HYPERTENSION}, "ana")
        self.assertEqual(self.form("ana", METFORMIN)["count"], 43)
        self.assertLess(self.fake.now, 20)

    # ---------------------------------------------------------- a refusal lasts
    def test_a_refused_question_stays_refused_everywhere_for_that_user(self):
        self.ask(verdicts("one_person"), question="Does my neighbour take metformin?")
        file = self.guard_file
        self.start(small=[ON_METFORMIN], big=[specs(spec(**METFORMIN))], guard_file=file)      # after a restart
        for spec_ in (METFORMIN, {"drug": " Metformin "}):
            again = self.form("ana", spec_)
            self.assertEqual(again["code"], "guardian")
            self.assertIn("refused to you earlier", again["reason"])
        asked = self.copilot.ask("ana", "new-chat", "Metformin users?")
        self.assertEqual(self.copilot.reply("ana", "new-chat", asked["id"], {"run": True})["counts"][0]["code"], "guardian")
        self.assertEqual(self.form("ben", METFORMIN)["count"], 43)

    def test_an_objection_raised_during_a_count_still_holds(self):
        self.start()
        review = self.copilot.guardian.review("ana", [METFORMIN], None, lambda event: None)
        self.service.veto({"drug": "METFORMIN"}, "ana", REASONS["narrowing"])      # from another tab, after this review
        self.assertEqual(self.copilot._decide("ana", [METFORMIN], review, lambda event: None)[0]["code"], "guardian")
        self.assertEqual(self.service.check(METFORMIN, "ana")["code"], "guardian")
        self.assertEqual(self.service.check(METFORMIN, "ben"), {"ok": True})

    def test_an_objection_comes_without_alternatives(self):
        self.start(verdicts("one_person"))
        self.service.count({"condition": HYPERTENSION}, "ana")
        result = self.form("ana", {"condition": DIABETES, "drug": "metformin"})
        self.assertEqual((result["code"], result["suggestions"]), ("guardian", []))

    # ---------------------------------------------------------- what the AI sees, and when it is asked
    def test_the_ai_sees_groups_in_words_across_chats_but_no_counts(self):
        self.start()
        self.service.count(METFORMIN, "ana")
        self.service.count({"drug": "metformin", "min_age_at_first_drug": 70}, "ana")       # refused by the rules
        self.form("ana", {"condition": HYPERTENSION})
        self.assertEqual(self.fake.data(GUARDIAN), [{"question": None, "groups": ["Patients with Hypertension"],
                                                     "earlier_groups": ["Patients who took metformin"], "verdicts_needed": 1}])
        for secret in ("43", "70", "refused", "small_count"):
            self.assertNotIn(secret, json.dumps(self.fake.data(GUARDIAN)))

    def test_no_ai_call_when_there_is_nothing_to_judge(self):
        self.start()
        self.assertEqual(self.form("ana", METFORMIN)["reviewed_by"], "rules")
        self.assertEqual(self.form("ana", METFORMIN)["count"], 43)
        self.assertEqual(self.fake.requests, [])

    def test_only_the_group_the_ai_objects_to_is_refused(self):
        two = plan(("Metformin", term("drug", "metformin")), ("Lisinopril", term("drug", "lisinopril")))
        self.start(verdicts("none", "narrowing"), small=[two], big=[specs(spec(**METFORMIN), spec(drug="lisinopril"))])
        asked = self.copilot.ask("ana", "c1", "Metformin and lisinopril users?")
        counts = self.copilot.reply("ana", "c1", asked["id"], {"run": True})["counts"]
        self.assertEqual([(c["ok"], c.get("code")) for c in counts], [(True, None), (False, "guardian")])

    # ---------------------------------------------------------- suggestions
    def test_a_small_group_gets_a_broader_one(self):
        self.start()
        result = self.form("ana", {"condition": DIABETES, "drug": "metformin", "min_age_at_first_drug": 70})
        self.assertEqual(result["code"], "small_count")
        first = result["suggestions"][0]
        self.assertEqual(first["cohort"], "Patients with Diabetes who took metformin")
        self.assertEqual(self.form("ana", first["spec"])["count"], 43)

    def test_removing_the_drug_also_removes_what_depends_on_it(self):
        self.start()
        result = self.form("ana", {"condition": DIABETES, "drug": "lisinopril", "min_age_at_first_drug": 40, "lab": {
            "code": "4548-4", "op": ">", "value": 7, "after_first_drug": True}})
        self.assertIn("Patients with Diabetes, with Hemoglobin A1c/Hemoglobin.total in Blood above 7 % at any time",
                      [s["cohort"] for s in result["suggestions"]])

    def test_a_group_already_counted_is_not_suggested(self):
        self.start()
        self.service.count(METFORMIN, "ana")
        self.assertEqual(self.form("ana", {"drug": "metformin", "gender": "F"})["suggestions"], [])

    def test_every_suggestion_is_broader_and_can_be_counted(self):
        rng = random.Random(4)
        values = {"condition": [DIABETES, HYPERTENSION], "drug": ["metformin", "lisinopril"], "gender": ["F", "M"],
                  "min_age_at_first_drug": [18, 40, 70], "max_age_at_first_drug": [75, 90],
                  "lab": [{"code": "4548-4", "op": op, "value": 7, "after_first_drug": after}
                          for op in ("<", ">") for after in (True, False)]}
        seen = 0
        for round_ in range(60):
            self.start()
            for _ in range(4):
                filters = {key: rng.choice(options) for key, options in values.items() if rng.random() < .5}
                if self.service.check(filters, "ana").get("code") == "invalid":
                    continue
                result = self.form("ana", filters)
                for suggestion in result.get("suggestions", []):
                    seen += 1
                    self.assertLess(self.service._cohort(result["spec"]), self.service._cohort(suggestion["spec"]) | {"x"})
                    self.assertEqual(self.service.check(suggestion["spec"], "ana"), {"ok": True})
            self.service.close()
        self.assertGreater(seen, 30)


if __name__ == "__main__":
    unittest.main()
