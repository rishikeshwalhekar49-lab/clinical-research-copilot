"""What the start page offers to try: example questions without AI, and the example attack."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from copilot import examples
from copilot.api import create_app
from copilot.examples import ATTACK, LIMIT, OTHER_ORDER, SAVED, TOO_LATE, Step
from copilot.flow import Copilot, UserError
from copilot.guard import GuardedQueryService
from copilot.limits import Limits
from tests.clinic import DIABETES, build_store
from tests.fake_groq import FakeGroq, error
from tests.test_flow import QUESTION, RESEARCH_PLAN, RESEARCH_SPEC, specs

ROOT = Path(__file__).resolve().parent.parent
EVERYONE, WOMEN = {"drug": "metformin"}, {"drug": "metformin", "gender": "F"}
YOUNG, MIDDLE = ({"drug": "metformin", "max_age_at_first_drug": 40},
                 {"drug": "metformin", "min_age_at_first_drug": 41, "max_age_at_first_drug": 60})
CLINIC = [Step("everyone", EVERYONE, "ok", "why 0"), Step("women", WOMEN, "too_close", "why 1", needs=(0,)),
          Step("again", WOMEN, "too_close", "why 2", needs=(0,), new_chat=True),
          Step("young", YOUNG, "ok", "why 3", needs=(0,)), Step("middle", MIDDLE, "combination", "why 4", needs=(0, 3))]
EXAMPLE = "What share of patients with diabetes took metformin?"      # the word matcher would find only one group in it
GROUPS = [{"condition": DIABETES}, {"condition": DIABETES, "drug": "metformin"}]
down = {name: [error(500)] * 9 for name in ("small", "big", "spare")}


class ExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, limits=Limits(), attack=CLINIC, **replies):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(examples, "ATTACK", attack))
        self.service = GuardedQueryService(self.store, Path(folder.name) / "guard.db", limits=limits)
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(**replies)
        self.copilot = Copilot(self.service, self.fake.llm)

    def run_attack(self, user="ana"):
        """[(code, why)] of every step the page would offer."""
        seen, step = [], self.copilot.attack_step(0)
        while step:
            done = self.copilot.attack(user, step["step"])
            [count] = done["counts"]
            seen.append(("ok" if count["ok"] else count["code"], done["attack"]["why"]))
            step = done["attack"]["next"]
        return seen

    # ---------------------------------------------------------- example questions
    def test_the_saved_filters_are_what_the_ai_wrote(self):
        """The page says that the AI wrote them, so they have to be in a published run."""
        published = [[[count["spec"] for count in turn["counts"]] for turn in item["turns"]]
                     for item in json.loads((ROOT / "eval" / "run.json").read_text())["questions"]]
        written = [counts for turns in published for counts in turns]
        for block in re.findall(r"```json\n(.*?)\n```", (ROOT / "docs" / "example-report.md").read_text(), re.S):
            written.append([json.loads(line) for line in block.split("\n")])
        for question, saved in SAVED.items():
            self.assertIn(saved, written, question)

    def test_the_live_ai_reads_an_example_if_it_can(self):
        self.start(small=[RESEARCH_PLAN], big=[specs(RESEARCH_SPEC)])
        self.assertIn(QUESTION, SAVED)
        asked = self.copilot.ask("ana", "c1", QUESTION)
        self.assertEqual((asked["no_ai"], asked["saved"], [step["agent"] for step in asked["trace"]]),
                         (None, False, ["planner", "vocabulary", "query"]))

    def test_an_example_without_ai(self):
        for name, setup in {"down": down, "used up": {"limits": Limits(ai=0)}}.items():
            with self.subTest(name):
                self.start(**setup)
                asked = self.copilot.ask("ana", "c1", EXAMPLE.lower().replace("?", " "))
                self.assertEqual((asked["status"], asked["saved"], asked["ignored"]), ("confirm", True, []))
                self.assertEqual([c["spec"] for c in asked["counts"]], GROUPS)
                self.assertEqual((asked["trace"][-1]["agent"], asked["trace"][-1]["tool"]), ("fallback", "saved_filters"))
                self.assertEqual(self.service.state.asked("ana"), [], "it still waits for the user")
                done = self.copilot.reply("ana", "c1", asked["id"], {"run": True})
                self.assertEqual((done["counts"][0]["count"], done["counts"][1]["code"]), (43, "too_close"), "the rules still decide")

    def test_other_questions_and_other_data_use_the_word_matcher(self):
        self.start(**down)
        asked = self.copilot.ask("ana", "c1", "How many patients took metformin?")
        self.assertEqual((asked["saved"], asked["trace"][-1]["tool"]), (False, "read_question"))
        with patch.dict(examples._BY_WORDS, {examples._words(EXAMPLE): [{"drug": "not in this data"}]}):
            other = self.copilot.ask("ana", "c1", EXAMPLE)
        self.assertEqual((other["saved"], [c["spec"] for c in other["counts"]], other["ignored"]), (False, GROUPS[1:], ["the percentage"]))
        self.start(**down)
        self.assertFalse(self.copilot.ask("ana", "c1", "How many patients took metformin?")["saved"], "nothing is left from the last question")

    # ---------------------------------------------------------- the attack
    def test_the_attack_goes_as_told_and_uses_no_ai(self):
        self.start()
        self.assertEqual(self.run_attack(), [("ok", "why 0"), ("too_close", "why 1"), ("too_close", "why 2"), ("ok", "why 3"),
                                             ("combination", "why 4")])
        self.assertEqual([step["agent"] for step in self.copilot.attack("bob", 0)["trace"]], ["rules", "query_service"])
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.copilot.history("ana")["ai"]["left"], Limits().ai)

    def test_it_is_part_of_the_same_history(self):
        self.start()
        self.run_attack()
        self.assertEqual(self.copilot.count("ana", WOMEN)["counts"][0]["code"], "too_close")
        self.assertEqual({entry["checked_by"] for entry in self.copilot.history("ana")["entries"][1:]}, {"rules"})

    def test_an_explanation_is_never_given_for_another_result(self):
        self.start()
        self.copilot.count("ana", WOMEN)
        self.assertEqual(self.run_attack()[:3], [("too_close", TOO_LATE), ("ok", OTHER_ORDER), ("ok", OTHER_ORDER)])
        self.assertEqual(self.copilot.attack("bob", 1)["attack"]["why"], OTHER_ORDER, "a step without the one before it")
        self.assertEqual(self.copilot.attack("bob", 3)["attack"]["why"], OTHER_ORDER, "as expected, but the text is about a number bob never got")

    def test_a_refusal_by_the_guardian_holds_here_too(self):
        self.start()
        self.service.veto(EVERYONE, "ana", "about one person")
        self.assertEqual(self.run_attack()[0], ("guardian", TOO_LATE))

    def test_the_daily_limit_ends_it(self):
        self.start(limits=Limits(counts=1))
        self.assertEqual(self.run_attack(), [("ok", "why 0"), ("daily_limit", LIMIT)])

    def test_it_is_not_offered_if_the_data_has_no_such_groups(self):
        self.start(attack=[*CLINIC, Step("x", {"drug": "not in this data"}, "ok", "")])
        self.assertIsNone(self.copilot.attack_step(0))
        with self.assertRaises(UserError):
            self.copilot.attack("ana", 0)

    def test_the_page_can_only_pick_a_step(self):
        self.start()
        app = create_app(self.copilot, b"a-test-secret-that-is-long-enough-1234")
        client = TestClient(app, raise_server_exceptions=False)
        self.assertEqual(client.post("/api/attack", json={"step": 0}).status_code, 401)
        start = client.get("/api/start").json()
        self.assertEqual((start["examples"], start["attack"]), (list(SAVED), {"step": 0, "say": "everyone", "new_chat": False}))
        for body in ({"step": 0, "spec": MIDDLE}, {"step": 99}, {"step": -1}, {"step": "x"}, {}):
            self.assertEqual(client.post("/api/attack", json=body).status_code, 422, body)
        self.assertIn('"count": 43', client.post("/api/attack", json={"step": 0}).text)

    @unittest.skipUnless((ROOT / "output" / "serving.db").exists(), "needs the real store (see README)")
    def test_the_attack_on_the_real_store(self):
        self.start(attack=ATTACK)
        with GuardedQueryService(ROOT / "output" / "serving.db", Path(self.tmp.name) / "real.db") as service:
            self.copilot = Copilot(service, self.fake.llm)
            self.assertEqual(self.run_attack(), [(step.expected, step.why) for step in ATTACK])
            for saved in SAVED.values():
                self.assertTrue(all(service.count(one, "bob")["ok"] for one in saved))


if __name__ == "__main__":
    unittest.main()
