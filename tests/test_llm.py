"""The AI client under rate limits, outages and wrong answers."""
import os
import unittest
from unittest import mock

import httpx2
from pydantic import BaseModel

from copilot.agents import Plan, QueryDraft
from copilot.llm import CALL_TIMEOUT, TOTAL_TIMEOUT, LLM, LLMBadAnswer, LLMUnavailable, strict_schema
from tests.fake_groq import FALLBACK, PLANNER, FakeGroq, error, says


class Colour(BaseModel):
    name: str


def not_red(answer):
    if answer.name == "red":
        raise ValueError("red is not allowed")


class ClientTests(unittest.TestCase):
    def ask(self, fake):
        self.events = []
        return fake.llm.ask("planner", "Pick a colour.", {"question": "q"}, Colour, not_red,
                            lambda event: event["outcome"] == "started" or self.events.append(event))

    def outcomes(self):
        return [(e["model"], e["outcome"]) for e in self.events]

    def test_good_answer(self):
        fake = FakeGroq(small=[says({"name": "blue"})])
        self.assertEqual(self.ask(fake).name, "blue")
        self.assertEqual(self.outcomes(), [(PLANNER, "ok")])
        self.assertEqual((self.events[0]["tokens_in"], self.events[0]["tokens_out"]), (100, 20))
        self.assertTrue(fake.requests[0]["response_format"]["json_schema"]["strict"])

    def test_waits_as_long_as_the_server_asks(self):
        fake = FakeGroq(small=[error(429, retry_after="3"), says({"name": "blue"})])
        self.ask(fake)
        self.assertEqual(fake.slept, [3.0])

    def test_uses_the_fallback_when_the_daily_quota_is_gone(self):
        fake = FakeGroq(small=[error(429, retry_after="3600")], spare=[says({"name": "blue"})])
        self.ask(fake)
        self.assertEqual(fake.slept, [])
        self.assertEqual(self.outcomes(), [(PLANNER, "rate_limited"), (FALLBACK, "ok")])

    def test_backs_off_then_falls_back_on_outages(self):
        for failure in (error(503), error(498), httpx2.ConnectError("down"), httpx2.ReadTimeout("slow")):
            with self.subTest(failure=repr(failure)):
                fake = FakeGroq(small=[failure, failure], spare=[says({"name": "blue"})])
                self.ask(fake)
                self.assertEqual(fake.slept, [1.0])
                self.assertEqual([m for m, _ in self.outcomes()], [PLANNER, PLANNER, FALLBACK])

    def test_a_removed_model_goes_straight_to_the_fallback(self):
        fake = FakeGroq(small=[error(404)], spare=[says({"name": "blue"})])
        self.ask(fake)
        self.assertEqual(self.outcomes(), [(PLANNER, "error_404"), (FALLBACK, "ok")])

    def test_gives_up_when_every_model_is_down(self):
        fake = FakeGroq(small=[error(500)] * 2, spare=[error(500)] * 2)
        with self.assertRaises(LLMUnavailable):
            self.ask(fake)
        self.assertEqual(len(self.events), 4)

    def test_total_time_is_limited(self):
        slow = (CALL_TIMEOUT, httpx2.ReadTimeout("slow"))
        fake = FakeGroq(small=[slow, slow], spare=[slow, slow])
        with self.assertRaises(LLMUnavailable):
            self.ask(fake)
        self.assertLessEqual(fake.now, TOTAL_TIMEOUT + CALL_TIMEOUT)
        self.assertEqual(len(self.events), 3)

    def test_a_bad_key_stops_at_once(self):
        fake = FakeGroq(small=[error(401)])
        with self.assertRaisesRegex(LLMUnavailable, "key was rejected"):
            self.ask(fake)

    def test_a_wrong_answer_gets_one_correction(self):
        wrong = {"not JSON": says("blue!"), "wrong shape": says({"colour": "blue"}), "fails our check": says({"name": "red"}),
                 "cut off": says('{"name": "bl', finish="length"), "empty": says(""),
                 "reported by Groq": error(400, "Generated JSON does not match the expected schema.")}
        for name, reply in wrong.items():
            with self.subTest(name):
                fake = FakeGroq(small=[reply, says({"name": "blue"})])
                self.assertEqual(self.ask(fake).name, "blue")
                self.assertIn("Not accepted", fake.requests[1]["messages"][-1]["content"])
                with self.assertRaises(LLMBadAnswer):
                    self.ask(FakeGroq(small=[reply, reply]))

    def test_groqs_own_rejection_is_passed_on_exactly(self):
        rejected = httpx2.Response(400, json={"error": {
            "message": "Generated JSON does not match the expected schema. Error: '/name' must be one of 'blue'",
            "code": "json_validate_failed", "failed_generation": '{"name": "teal"}'}})
        fake = FakeGroq(small=[rejected, says({"name": "blue"})])
        self.ask(fake)
        wrote, told = fake.requests[1]["messages"][-2:]
        self.assertEqual(wrote, {"role": "assistant", "content": '{"name": "teal"}'})
        self.assertIn("'/name' must be one of 'blue'", told["content"])

    def test_without_a_key_nothing_is_called(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}):
            with self.assertRaisesRegex(LLMUnavailable, "no AI key"):
                LLM.from_env().ask("planner", "", {}, Colour)

    def test_schemas_follow_groqs_strict_rules(self):
        def visit(node):
            if isinstance(node, dict):
                if "properties" in node and node.get("type") == "object":
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                    self.assertIs(node["additionalProperties"], False)
                for value in node.values():
                    visit(value)
            elif isinstance(node, list):
                for value in node:
                    visit(value)
        for schema in (Plan, QueryDraft):
            visit(strict_schema(schema))
            self.assertNotRegex(str(strict_schema(schema)), "maxLength|minimum|default|'title'")


if __name__ == "__main__":
    unittest.main()
