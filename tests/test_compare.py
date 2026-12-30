"""Percentages and differences: right, and never a way around the privacy rules."""
import json
import random
import tempfile
import unittest
from pathlib import Path

from copilot.audit import isolates_small_group
from copilot.compare import contains
from copilot.flow import Copilot
from copilot.guard import GuardedQueryService
from copilot.models import asks_for_share, share_of_everyone
from tests.clinic import DIABETES, build_store
from tests.fake_groq import FakeGroq
from tests.test_flow import A1C, ON_METFORMIN, plan, spec, specs, term

METFORMIN, OVER_40 = {"drug": "metformin"}, {"drug": "metformin", "min_age_at_first_drug": 40}
DRUG, OLDER = term("drug", "metformin"), term("age", "40 or older")


class CompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, small=(), big=(), k=10):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = GuardedQueryService(self.store, Path(folder.name) / "guard.db", k=k)
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(small=small, big=big)
        self.copilot = Copilot(self.service, self.fake.llm)

    def answer(self, question, planned, *filters):
        """What the user sees before and after confirming."""
        self.start([planned], [specs(*(spec(**f) for f in filters))])
        asked = self.copilot.ask("ana", "c1", question)
        self.assertEqual(asked["status"], "confirm", asked)
        return asked, self.copilot.reply("ana", "c1", asked["id"], {"run": True})

    # ------------------------------------------------------ percentages
    def test_a_share(self):
        asked, done = self.answer("What share of metformin patients were 40 or older?",
                                  plan(("on metformin", DRUG), ("on metformin, 40 or older", DRUG, OLDER),
                                       cannot_express=["share"]), METFORMIN, OVER_40)
        self.assertEqual((asked["also"], asked["ignored"]), ("You will also see the second as a percentage of the first.", []))
        self.assertEqual([c["count"] for c in done["counts"]], [43, 23])
        self.assertEqual(done["counts"][1]["share"], {"of": 0, "percent": 53.5, "rest": 20, "text":
                         "of 43 patients who took metformin. The other 20 are not in this group."})
        self.assertNotIn("share", done["counts"][0])
        self.assertEqual(done["trace"][-1]["agent"], "calculator")

    def test_the_whole_group_may_come_second(self):
        _, done = self.answer("What share of metformin patients were 40 or older?",
                              plan(("40 or older", DRUG, OLDER), ("all", DRUG)), OVER_40, METFORMIN)
        self.assertEqual((done["counts"][0]["share"]["percent"], done["counts"][0]["share"]["of"]), (53.5, 1))

    def test_no_percentage_when_it_would_give_away_the_rest(self):
        # 40 of 43: the other 3 would be known.
        _, done = self.answer("What share of metformin patients were under 70?", plan(("all", DRUG), ("under 70", DRUG, term("age", "under 70"))),
                              METFORMIN, {**METFORMIN, "max_age_at_first_drug": 69})
        whole, part = done["counts"]
        self.assertEqual((whole["count"], part["ok"], part["code"]), (43, False, "too_close"))
        self.assertNotIn("share", part)
        self.assertEqual(done["trace"][-1]["outcome"], "hidden")

    def test_no_percentage_when_the_larger_group_is_private(self):
        self.start([plan(("all", DRUG), ("40 or older", DRUG, OLDER))], [specs(spec(**METFORMIN), spec(**OVER_40))])
        self.copilot.count("ana", {**METFORMIN, "max_age_at_first_drug": 69})       # now "all" is 3 patients away
        asked = self.copilot.ask("ana", "c1", "What share of metformin patients were 40 or older?")
        whole, part = self.copilot.reply("ana", "c1", asked["id"], {"run": True})["counts"]
        self.assertEqual((whole["ok"], part["count"]), (False, 23))
        self.assertEqual(part["share"], {"of": 0, "percent": None, "rest": None, "text":
                         "No percentage, because the larger group is kept private."})

    def test_a_share_of_all_patients(self):
        asked, done = self.answer("What percentage of patients took metformin?", plan(("all patients",), ("on metformin", DRUG)), METFORMIN)
        self.assertEqual(asked["also"], "You will also see it as a percentage of all 58 patients.")
        self.assertEqual(done["counts"][0]["share"], {"of": None, "percent": 74.1, "rest": 15, "text":
                         "of all 58 patients. The other 15 are not in this group."})

    def test_everybody_knows_the_total(self):
        self.start(k=16)        # 43 women of 58: with the total, the 15 men would be known
        refused = self.service.count({"gender": "F"}, "ana")
        self.assertEqual(refused["code"], "too_close")
        self.assertIn("together with the total", refused["reason"])

    def test_the_total_counts_in_combinations(self):
        self.start(k=4)
        young, middle = ({**METFORMIN, "max_age_at_first_drug": 40}, {**METFORMIN, "min_age_at_first_drug": 41, "max_age_at_first_drug": 70})
        for filters in ({"gender": "M"}, young):
            self.assertTrue(self.service.count(filters, "ana")["ok"], filters)
        self.assertEqual(self.service.count(middle, "ana")["code"], "combination", "58 - 15 - 20 - 20 = 3 people over 70")

    def test_a_group_equal_to_an_earlier_answer_does_not_hide_the_share(self):
        """The rest of "women among everyone" is the men, who were counted before. Hiding it would protect nothing."""
        self.start([plan(("all patients",), ("women", term("gender", "women")))], [specs(spec(gender="F"))])
        self.copilot.count("ana", {"gender": "M"})
        asked = self.copilot.ask("ana", "c1", "What share of patients are women?")
        self.assertEqual(self.copilot.reply("ana", "c1", asked["id"], {"run": True})["counts"][0]["share"]["rest"], 15)

    def test_the_planner_has_to_start_from_the_right_group(self):
        """Each of these was a real answer of the real AI, or close to one."""
        right = plan(("all", DRUG), ("40 or older", DRUG, OLDER))
        for wrong in (ON_METFORMIN,                                                         # only one group
                      plan(("all patients",), ("40 or older", DRUG, OLDER)),                # a share of everyone
                      plan(("40 or older", DRUG, OLDER), ("40 or older", DRUG, OLDER)),     # the same group twice
                      plan(("all", DRUG), ("diabetes", term("condition", "diabetes")))):    # not a part of it
            self.start([wrong, right], [specs(spec(**METFORMIN), spec(**OVER_40))])
            asked = self.copilot.ask("ana", "c1", "What share of metformin patients were 40 or older?")
            self.assertEqual([c["spec"] for c in asked["counts"]], [METFORMIN, OVER_40])

    def test_the_same_term_in_other_words_is_no_new_group(self):
        women, female = term("gender", "women"), term("gender", "female")
        self.start([plan(("women", women), ("women", female)), plan(("women", women), ("women on it", female, DRUG))],
                   [specs(spec(gender="F"), spec(gender="F", **METFORMIN))])
        asked = self.copilot.ask("ana", "c1", "What share of women took metformin?")
        self.assertEqual(len(asked["counts"][1]["spec"]), 2)

    def test_a_missing_percentage_is_pointed_out(self):
        # The plan was right, but the filters forgot the age.
        asked, done = self.answer("What share of metformin patients were 40 or older?",
                                  plan(("a", DRUG), ("b", DRUG, OLDER)), METFORMIN, METFORMIN)
        self.assertEqual((asked["also"], asked["ignored"]), (None, ["40", "the percentage"]))
        self.assertEqual(done["ignored"], ["40", "the percentage"], "the report has to say so too")

    def test_a_share_of_everyone_or_of_a_group(self):
        for text in ("What share of patients took metformin?", "What percentage of all patients had a stroke?", "women as a percentage of all patients",
                     "What % of the patients have asthma?", "What proportion of people in this dataset have diabetes?"):
            self.assertTrue(share_of_everyone(text), text)
        for text in ("What share of patients with diabetes took metformin?", "What percentage of all patients on warfarin are men?",
                     "What share of women took metformin?", "What share of tamoxifen patients are women?",
                     "What proportion of patients aged 65 or older took it?", "What share of patients who had a stroke are men?"):
            self.assertFalse(share_of_everyone(text), text)

    def test_words_that_ask_for_a_share(self):
        for text in ("What share of women took metformin?", "what percentage took it", "What % of men have asthma?",
                     "the proportion of adults", "women as a percentage of all", "What fraction of patients had a stroke?"):
            self.assertTrue(asks_for_share(text), text)
        for text in ("HbA1c above 5.7% later", "above 5.7 percent of total", "a left ventricular ejection fraction below 40",
                     "over 7 % of hemoglobin", "How many patients share a room?"):
            self.assertFalse(asks_for_share(text), text)

    # ------------------------------------------------------ differences
    def test_a_difference(self):
        asked, done = self.answer("Compare men and women.", plan(("men", term("gender", "men")), ("women", term("gender", "women"))),
                                  {"gender": "M"}, {"gender": "F"})
        self.assertEqual(asked["also"], "You will also see the difference between the two.")
        self.assertEqual(done["difference"], {"number": 28, "text": "more patients in the second group than in the first."})

    def test_a_small_difference_is_not_shown(self):
        _, done = self.answer("Compare those up to 40 with those of 41 to 70 on metformin.", plan(("a", DRUG), ("b", DRUG)),
                              {**METFORMIN, "max_age_at_first_drug": 40},
                              {**METFORMIN, "min_age_at_first_drug": 41, "max_age_at_first_drug": 70})
        self.assertEqual([c["count"] for c in done["counts"]], [20, 20])
        self.assertIsNone(done["difference"]["number"])
        self.assertIn("fewer than 10 patients apart", done["difference"]["text"])

    def test_no_difference_with_a_private_group(self):
        _, done = self.answer("Compare women of 70 and older with men.", plan(("a", DRUG), ("b", term("gender", "men"))),
                              {**METFORMIN, "min_age_at_first_drug": 70}, {"gender": "M"})
        self.assertEqual(done["difference"], {"number": None, "text": "No difference, because one of the groups is kept private."})

    def test_two_unrelated_counts_are_not_compared(self):
        asked, done = self.answer("How many men and how many women are there?",
                                  plan(("men", term("gender", "men")), ("women", term("gender", "women"))), {"gender": "M"}, {"gender": "F"})
        self.assertEqual((asked["also"], done["difference"]), (None, None))

    # ------------------------------------------------------ what must never happen
    def test_the_ai_sees_no_number(self):
        self.answer("What share of metformin patients were 40 or older?", plan(("all", DRUG), ("40 or older", DRUG, OLDER)), METFORMIN, OVER_40)
        sent = json.dumps([request["messages"][1:] for request in self.fake.requests])
        for number in ("43", "23", "53.5", "58"):
            self.assertNotIn(number, sent)

    def test_the_rest_is_only_told_about_answers_the_user_has(self):
        self.start()
        self.service.count(METFORMIN, "ana")
        self.assertIsNone(self.service.rest("ana", METFORMIN, OVER_40))
        self.service.count(OVER_40, "ben")
        self.assertIsNone(self.service.rest("ana", METFORMIN, OVER_40), "that is somebody else's answer")
        self.service.count(OVER_40, "ana")
        self.assertEqual(self.service.rest("ana", METFORMIN, OVER_40), 20)
        self.assertIsNone(self.service.rest("ana", OVER_40, METFORMIN))
        self.assertEqual(self.service.rest("ana", {}, METFORMIN), 15)
        up_to_70 = {**METFORMIN, "max_age_at_first_drug": 70}
        self.assertTrue(self.service.count(up_to_70, "cleo")["ok"] and self.service.count(OVER_40, "cleo")["ok"])
        self.assertIsNone(self.service.rest("cleo", up_to_70, OVER_40), "they overlap, but neither is part of the other")
        self.assertTrue(self.service.count({"gender": "F"}, "dan")["ok"] and self.service.count({"gender": "M"}, "dan")["ok"])
        self.assertIsNone(self.service.rest("dan", {"gender": "F"}, {"gender": "M"}), "no man is part of the women")

    def test_a_small_rest_stays_hidden_even_if_both_counts_got_out(self):
        self.start()
        up_to_70 = {**METFORMIN, "max_age_at_first_drug": 70}
        for filters in (METFORMIN, up_to_70):       # the guard would refuse the second one, so write them down directly
            self.service._remember("ana", self.service._prepare(filters)[1], filters)
        self.assertIsNone(self.service.rest("ana", METFORMIN, up_to_70))

    def test_part_of_is_only_said_when_the_filters_guarantee_it(self):
        self.start()
        lab = {"code": A1C, "op": ">", "value": 7.0}
        self.assertFalse(contains({**METFORMIN, "lab": {**lab, "after_first_drug": True}}, {**METFORMIN, "lab": lab}))
        self.assertTrue(contains({**METFORMIN, "lab": lab}, {**METFORMIN, "lab": {**lab, "after_first_drug": True}}))
        self.assertFalse(contains({"lab": {**lab, "op": "<"}}, {"lab": lab}))
        rng, yes = random.Random(7), 0

        def pick():
            filters = {}
            if rng.random() < .3: filters["gender"] = rng.choice("FM")
            if rng.random() < .3: filters["condition"] = rng.choice([DIABETES, "38341003"])
            if rng.random() < .7: filters["drug"] = rng.choice(["metformin", "metformin", "lisinopril"])
            if "drug" in filters and rng.random() < .4: filters["min_age_at_first_drug"] = rng.choice([20, 30, 50, 60])
            if "drug" in filters and rng.random() < .4: filters["max_age_at_first_drug"] = rng.choice([30, 50, 60, 90])
            if rng.random() < .5:
                filters["lab"] = {"code": A1C, "op": rng.choice([">", ">=", "<", "<=", "="]), "value": rng.choice([7.0, 7.1, 7.2]),
                                  "after_first_drug": "drug" in filters and rng.random() < .5}
            return filters
        for _ in range(6000):
            whole, part = pick(), pick()
            if contains(whole, part):
                yes += 1
                self.assertLessEqual(self.service._cohort(part) if part else set(), self.service._cohort(whole) if whole else
                                     self.service._cohort(part), (whole, part))
        self.assertGreater(yes, 300)

    def test_what_a_percentage_tells_was_already_audited(self):
        """If a history is safe, it stays safe with "one minus the other" added as an answer of its own."""
        rng, tried = random.Random(11), 0
        for _ in range(400):
            people, history = range(60), []
            for _ in range(rng.randint(2, 6)):
                inside = rng.choice(history) if history and rng.random() < .6 else people
                cohort = frozenset(p for p in inside if rng.random() < .6)
                if cohort and not isolates_small_group([*history, cohort], 5):
                    history.append(cohort)
            for whole in history:
                for part in history:
                    if part < whole:
                        tried += 1
                        self.assertFalse(isolates_small_group([*history, whole - part], 5))
        self.assertGreater(tried, 100)


if __name__ == "__main__":
    unittest.main()
