"""The whole flow, from question to count, with a fake Groq and a made-up clinic."""
import json
import tempfile
import unittest
from pathlib import Path

from copilot.describe import exclusions
from copilot.flow import Copilot, NotWaiting
from copilot.guard import GuardedQueryService
from copilot.vocab import Vocabulary
from tests.clinic import DIABETES, HYPERTENSION, build_store
from tests.fake_groq import PLANNER, QUERY, FakeGroq, error, says

A1C = "4548-4"
QUESTION = "How many adults with diabetes who started metformin later had an HbA1c above 5.7%?"


def term(kind, text, excluded=False):
    return {"kind": kind, "text": text, "excluded": excluded}


def plan(*steps, request="count", cannot_express=()):
    return says({"request": request, "cannot_express": list(cannot_express),
                 "steps": [{"question": q, "terms": terms} for q, *terms in steps]})


def spec(**filters):
    empty = dict.fromkeys(("condition", "drug", "min_age_at_first_drug", "max_age_at_first_drug", "gender", "lab"))
    return {**empty, **filters}


def specs(*items):
    return says({"specs": list(items)})


RESEARCH_PLAN = plan((QUESTION, term("condition", "diabetes"), term("drug", "metformin"), term("lab", "HbA1c")))
RESEARCH_SPEC = spec(condition=DIABETES, drug="metformin", min_age_at_first_drug=18,
                     lab={"code": A1C, "op": ">", "value": 5.7, "after_first_drug": True})
ON_METFORMIN = plan(("Who took metformin?", term("drug", "metformin")))


class FlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, small=(), big=(), spare=()):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = GuardedQueryService(self.store, Path(folder.name) / "guard.db")
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(small=small, big=big, spare=spare)
        self.copilot = Copilot(self.service, self.fake.llm)

    def answered(self, user):
        return len(self.service.state.history(user))

    def test_question_to_count(self):
        self.start([RESEARCH_PLAN], [specs(RESEARCH_SPEC)])
        asked = self.copilot.ask("ana", "c1", QUESTION)
        self.assertEqual((asked["status"], asked["ignored"]), ("confirm", []))
        self.assertEqual(asked["counts"][0]["cohort"],
                         "Patients with Diabetes who took metformin, aged 18 or older at the first dose, with "
                         "Hemoglobin A1c/Hemoglobin.total in Blood above 5.7 % on a later day than the first dose")
        self.assertEqual(self.answered("ana"), 0, "nothing may be counted before the user confirms")
        done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
        self.assertEqual((done["status"], done["counts"][0]["count"]), ("answered", 43))
        self.assertEqual([e["agent"] for e in done["trace"]], ["planner", "vocabulary", "query", "rules", "guardian", "query_service"])

    def test_the_ai_never_sees_counts_or_refusals(self):
        follow_up = plan(("Women who took metformin", term("drug", "metformin")))
        self.start([ON_METFORMIN, follow_up, ON_METFORMIN],
                   [specs(spec(drug="metformin")), specs(spec(drug="metformin", gender="F")), specs(spec(drug="metformin"))])
        for question, ok in [("Who took metformin?", True), ("and only women?", False), ("and everyone?", True)]:
            asked = self.copilot.ask("ana", "c1", question)
            done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
            self.assertEqual(done["counts"][0]["ok"], ok)
        self.assertEqual(self.fake.data(PLANNER)[1]["earlier_counts"], ["Patients who took metformin"])
        sent = json.dumps(self.fake.requests)
        for secret in ("43", "too_close", "refused", "fewer than 10"):
            self.assertNotIn(secret, sent)

    def test_an_unknown_drug_is_reported_not_dropped(self):
        self.start([plan(("Diabetes on Ozempic", term("condition", "diabetes"), term("drug", "Ozempic")))])
        done = self.copilot.ask("ana", "c1", "How many people with diabetes take Ozempic?")
        self.assertEqual(done["status"], "cannot_count")
        self.assertIn("Ozempic", done["message"])

    def test_a_rare_condition_gets_the_same_message_as_an_absent_one(self):
        messages = []
        for name in ("Rare thing", "Moon fever"):
            self.start([plan(("q", term("condition", name)))])
            messages.append(self.copilot.ask("ana", "c1", f"Who has {name}?")["message"].replace(name, "X"))
        self.assertEqual(*messages)

    def test_the_query_agent_cannot_drop_or_swap_a_term(self):
        both = plan(("Diabetes on metformin", term("condition", "diabetes"), term("drug", "metformin")))
        good = spec(condition=DIABETES, drug="metformin")
        for name, bad in {"dropped": spec(condition=DIABETES), "swapped": spec(condition=HYPERTENSION, drug="metformin"),
                          "invented": spec(condition=DIABETES, drug="aspirin")}.items():
            with self.subTest(name):
                self.start([both], [specs(bad), specs(good)])
                asked = self.copilot.ask("ana", "c1", "Diabetes on metformin?")
                self.assertEqual(asked["counts"][0]["spec"], {"condition": DIABETES, "drug": "metformin"})
                self.start([both], [specs(bad), specs(bad)])
                asked = self.copilot.ask("ana", "c1", "Diabetes on metformin?")
                self.assertEqual(asked["trace"][-1]["agent"], "fallback", "the AI's filters must not be used")
                self.assertEqual(asked["counts"][0]["spec"], {"condition": DIABETES, "drug": "metformin"})

    def test_filters_the_query_service_rejects_are_corrected(self):
        self.start([plan(("Adults with diabetes", term("condition", "diabetes")))],
                   [specs(spec(condition=DIABETES, min_age_at_first_drug=18)), specs(spec(condition=DIABETES))])
        asked = self.copilot.ask("ana", "c1", "How many adults have diabetes?")
        self.assertEqual((asked["status"], asked["counts"][0]["spec"]), ("confirm", {"condition": DIABETES}))
        self.assertIn("needs a 'drug'", self.fake.requests[2]["messages"][-1]["content"])

    def test_sql_and_ids_from_the_ai_are_rejected(self):
        for bad in ({"sql": "SELECT * FROM patients"}, {**spec(drug="metformin"), "patient_id": "p1"}):
            self.start([ON_METFORMIN], [specs(bad), specs(bad)])
            asked = self.copilot.ask("ana", "c1", "Who took metformin?")
            self.assertEqual((asked["trace"][-1]["agent"], [c["spec"] for c in asked["counts"]]),
                             ("fallback", [{"drug": "metformin"}]), "only our own reading may be offered")

    def test_what_was_left_out_is_shown(self):
        self.start([plan(("Who took metformin?", term("drug", "metformin")), cannot_express=["since 2015"])],
                   [specs(spec(drug="metformin"))])
        asked = self.copilot.ask("ana", "c1", "Who took metformin since 2015 for diabetes, 1,000 mg?")
        self.assertEqual(asked["ignored"], ["since 2015", "Diabetes", "1,000"])

    def test_a_misread_number_is_shown(self):
        wrong = {**RESEARCH_SPEC, "lab": {**RESEARCH_SPEC["lab"], "value": 7.5}}
        self.start([RESEARCH_PLAN], [specs(wrong)])
        self.assertEqual(self.copilot.ask("ana", "c1", QUESTION)["ignored"], ["5.7"])

    def test_a_question_that_leaves_patients_out_never_counts_the_opposite_group(self):
        for question, *plan_parts in [
                ("Diabetes patients who never took metformin", term("drug", "metformin")),              # the AI missed it
                ("Diabetes patients who never took metformin", term("drug", "metformin", excluded=True)),
                ("Patients who didn’t have a heart attack", term("condition", "heart attack")),
                ("Diabetes patients not yet on any treatment", term("drug", "metformin", excluded=True))]:
            self.start([plan((question, term("condition", "diabetes"), *plan_parts))])
            asked = self.copilot.ask("ana", "c1", question)
            self.assertEqual(asked["status"], "cannot_count", question)
            self.assertIn("I can't leave patients out", asked["message"])
        self.start([plan(("Everyone on it", term("drug", "metformin")), cannot_express=["not taking metformin"])])
        self.assertEqual(self.copilot.ask("ana", "c1", "Everybody off it")["status"], "cannot_count")

    def test_an_exclusion_the_filters_may_cover_is_pointed_out(self):
        under_80 = plan(("On metformin and under 80", term("drug", "metformin"), term("age", "under 80", excluded=True)))
        self.start([under_80], [specs(spec(drug="metformin", max_age_at_first_drug=79))])
        asked = self.copilot.ask("ana", "c1", "Who took metformin, not counting those aged 80 or older?")
        self.assertEqual((asked["leaves_out"], asked["ignored"]), (["not counting those aged"], []))

    def test_ordinary_questions_raise_no_exclusion_warning(self):
        for question in ("HbA1c no more than 7", "not older than 40", "non-small cell lung cancer", "What do we know?"):
            self.assertEqual(exclusions(question), [], question)
        for question in ("no diabetes", "without asthma", "isn't on metformin", "ISN’T ON METFORMIN", "all except men"):
            self.assertEqual(len(exclusions(question)), 1, question)

    def test_a_lab_named_together_with_its_limit_is_found(self):
        for text in ("HbA1c > 5.7%", "HbA1c above 5.7", "hba1c of at least 5.7 %", "HbA1c 5.7", "HbA1c≥5.7"):
            self.start([plan((QUESTION, term("condition", "diabetes"), term("drug", "metformin"), term("lab", text)))],
                       [specs(RESEARCH_SPEC)])
            self.assertEqual(self.copilot.ask("ana", "c1", QUESTION)["status"], "confirm", text)

    def test_a_dropped_gender_is_corrected(self):
        women = plan(("Women on metformin", term("gender", "women"), term("drug", "metformin")))
        self.start([women], [specs(spec(drug="metformin")), specs(spec(drug="metformin", gender="F"))])
        asked = self.copilot.ask("ana", "c1", "Women on metformin")
        self.assertEqual(asked["counts"][0]["cohort"], "Female patients who took metformin")
        not_men = plan(("Without men", term("gender", "men", excluded=True), term("drug", "metformin")))
        self.start([not_men], [specs(spec(drug="metformin", gender="M")), specs(spec(drug="metformin", gender="F"))])
        asked = self.copilot.ask("ana", "c1", "Metformin, excluding men")
        self.assertEqual((asked["counts"][0]["cohort"], asked["ignored"]), ("Female patients who took metformin", []))

    def test_a_gender_or_adults_that_both_agents_dropped_is_shown(self):
        everyone, women, men = spec(drug="metformin"), spec(drug="metformin", gender="F"), spec(drug="metformin", gender="M")
        adults = spec(drug="metformin", min_age_at_first_drug=18)
        for question, made, missing in [
                ("Women on metformin", [everyone], ["women"]), ("Female or male on metformin", [everyone], []),
                ("Compare men and women on metformin", [men, women], []), ("Compare men and women on metformin", [men], ["women"]),
                ("Metformin excluding men", [women], []), ("Adults on metformin", [everyone], ["adults"]),
                ("Adults on metformin", [adults], []), ("Management of metformin", [everyone], [])]:
            self.start([plan(*[(question, term("drug", "metformin"))] * len(made))], [specs(*made)])
            self.assertEqual(self.copilot.ask("ana", "c1", question)["ignored"], missing, question)

    def test_gender_and_age_are_not_looked_up_as_conditions(self):
        self.start([plan(("Women over 65 on metformin", term("gender", "women"), term("age", "over 65"), term("drug", "metformin")))],
                   [specs(spec(drug="metformin", gender="F", min_age_at_first_drug=66))])
        asked = self.copilot.ask("ana", "c1", "Women over 65 on metformin")
        self.assertEqual(asked["counts"][0]["cohort"], "Female patients who took metformin, aged 66 or older at the first dose")
        self.assertEqual([t["kind"] for t in self.fake.data(QUERY)[0]["counts"][0]["terms"]], ["drug"])
        self.assertEqual(self.fake.data(QUERY)[0]["counts"][0]["also"], ["women", "over 65"])

    def test_a_similar_spelling_is_asked_about(self):
        self.start([plan(("q", term("drug", "metfromin")))], [specs(spec(drug="metformin"))])
        asked = self.copilot.ask("ana", "c1", "Who took metfromin?")
        self.assertEqual(asked["choices"][0]["options"], [{"code": "metformin", "label": "metformin"}])
        with self.assertRaises(ValueError):
            self.copilot.reply("ana", "c1", asked["id"], {"codes": ["lisinopril"]})
        confirm = self.copilot.reply("ana", "c1", asked["id"], {"codes": ["metformin"]})
        self.assertEqual(confirm["status"], "confirm")
        self.assertEqual(self.copilot.reply("ana", "c1", confirm["id"], {"run": True})["counts"][0]["count"], 43)

    def test_two_conditions_in_one_count_are_explained(self):
        self.start([plan(("q", term("condition", "diabetes"), term("condition", "hypertension")))])
        self.assertIn("only one condition", self.copilot.ask("ana", "c1", "Diabetes and hypertension?")["message"])

    def test_requests_for_single_patients_are_declined(self):
        self.start([plan(request="individual")])
        done = self.copilot.ask("ana", "c1", "List the patients on metformin")
        self.assertEqual(done["status"], "declined")

    def test_cancel_counts_nothing(self):
        self.start([ON_METFORMIN], [specs(spec(drug="metformin"))])
        asked = self.copilot.ask("ana", "c1", "Who took metformin?")
        self.assertEqual(self.copilot.reply("ana", "c1", asked["id"], {"cancel": True})["status"], "cancelled")
        self.assertEqual(self.answered("ana"), 0)

    def test_only_the_waiting_question_can_be_confirmed(self):
        self.start([ON_METFORMIN, RESEARCH_PLAN], [specs(spec(drug="metformin")), specs(RESEARCH_SPEC)])
        old = self.copilot.ask("ana", "c1", "Who took metformin?")
        new = self.copilot.ask("ana", "c1", QUESTION)
        for user, chat, waiting in [("ana", "c1", old["id"]), ("eve", "c1", new["id"]), ("ana", "c2", new["id"])]:
            with self.assertRaises(NotWaiting):
                self.copilot.reply(user, chat, waiting, {"run": True})
        done = self.copilot.reply("ana", "c1", new["id"], {"run": True})
        self.assertEqual(done["counts"][0]["spec"]["condition"], DIABETES)
        with self.assertRaises(NotWaiting):
            self.copilot.reply("ana", "c1", new["id"], {"run": True})

    def test_edited_filters_are_checked_again(self):
        self.start([ON_METFORMIN], [specs(spec(drug="metformin"))])
        asked = self.copilot.ask("ana", "c1", "Who took metformin?")
        for bad in ([], [{}], [{"patient_id": "x"}], [{"drug": "aspirin"}], "drop table", [None]):
            with self.assertRaises(ValueError):
                self.copilot.reply("ana", "c1", asked["id"], {"run": True, "specs": bad})
        done = self.copilot.reply("ana", "c1", asked["id"], {"run": True, "specs": [{"drug": "Metformin", "gender": "female"}]})
        self.assertEqual((done["counts"][0]["cohort"], done["counts"][0]["count"]),
                         ("Female patients who took metformin", 43))

    def test_a_new_chat_does_not_reset_the_guard(self):
        women = plan(("Women who took metformin", term("drug", "metformin")))
        self.start([ON_METFORMIN, women], [specs(spec(drug="metformin")), specs(spec(drug="metformin", gender="F"))])
        codes = []
        for chat in ("c1", "c2"):
            asked = self.copilot.ask("ana", chat, "Metformin?")
            codes.append(self.copilot.reply("ana", chat, asked["id"], {"run": True})["counts"][0].get("code"))
        self.assertEqual(codes, [None, "too_close"])

    def test_when_the_ai_is_down_the_question_is_read_without_it(self):
        self.start([error(500)] * 2, spare=[error(500)] * 2)
        asked = self.copilot.ask("ana", "c1", "How many women who died took metformin?")
        self.assertEqual((asked["status"], len(asked["trace"])), ("confirm", 5))
        self.assertIn("busy", asked["no_ai"])
        self.assertEqual(asked["ignored"], ["died"])
        self.assertEqual(self.answered("ana"), 0, "it still needs the user's confirmation")
        done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
        self.assertEqual(done["counts"][0]["count"], 43)

    def test_when_nothing_can_read_the_question_the_form_is_left(self):
        self.start([error(500)] * 2, spare=[error(500)] * 2)
        for question in ("Which patients never took metformin?", "Patients over 500 on metformin"):
            done = self.copilot.ask("ana", "c1", question)
            self.assertEqual((done["status"], done["trace"][-1]["outcome"]), ("no_ai", "not_understood"))
        self.assertEqual(self.service.count({"drug": "metformin"}, "ana")["count"], 43)

    def test_an_ai_that_just_failed_is_not_waited_for_again(self):
        self.start([error(500)] * 2, spare=[error(500)] * 2)
        self.copilot.ask("ana", "c1", "Who took metformin?")
        sent = len(self.fake.requests)
        again = self.copilot.ask("bob", "c1", "Who took lisinopril?")
        self.assertEqual((again["status"], len(self.fake.requests)), ("confirm", sent))
        self.fake.now += 31
        self.fake.replies["small"] = [ON_METFORMIN]
        self.fake.replies["big"] = [specs(spec(drug="metformin"))]
        self.assertIsNone(self.copilot.ask("ana", "c2", "Who took metformin?")["no_ai"])

    def test_question_length(self):
        self.start()
        for bad in ("", "   ", "x" * 501):
            with self.assertRaises(ValueError):
                self.copilot.ask("ana", "c1", bad)


class SearchTests(unittest.TestCase):
    vocabulary = Vocabulary({
        "condition": {"1": "Diabetes", "2": "Suspected lung cancer (situation)", "3": "Small cell carcinoma of lung (disorder)",
                      "4": "Myocardial Infarction", "5": "History of myocardial infarction (situation)"},
        "drug": {d: d for d in ("prednisone", "acetaminophen", "acetaminophen / oxycodone")},
        "lab": {"6": "Glucose in blood (mg/dL)", "7": "Glucose in serum or plasma (mg/dL)", "8": "Body Mass Index (kg/m2)"}})

    def test_match(self):
        for kind, phrase, codes, sure in [
                ("condition", "Type 2 Diabetes", ("1",), True), ("condition", "heart attack", ("4",), True),
                ("condition", "lung cancer", ("2", "3"), False), ("drug", "Tylenol", ("acetaminophen",), True),
                ("drug", "Percocet", ("acetaminophen / oxycodone",), True), ("drug", "prednisolone", ("prednisone",), False),
                ("lab", "blood sugar", ("6", "7"), False), ("condition", "BMI", ("8",), True), ("drug", "%", (), False),
                ("drug", "ozempic", (), False)]:
            with self.subTest(phrase):
                self.assertEqual(self.vocabulary.match(kind, phrase)[1:], (codes, sure))


if __name__ == "__main__":
    unittest.main()
