"""The live trace: every step arrives while the work is still going on, and nothing private is in it."""
import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path

from copilot.api import COOKIE, CRASH, SafeHeaders, Users, create_app, stream
from copilot.flow import Copilot, UserError
from copilot.guard import GuardedQueryService
from tests.clinic import DIABETES, build_store
from tests.fake_groq import FakeGroq, error, says
from tests.test_flow import ON_METFORMIN, spec, specs

SECRET = b"a-test-secret-that-is-long-enough-1234"
CHAT = "chat-0001"


def read(chunk):
    return json.loads(chunk.removeprefix("data: "))


class StreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def start(self, **replies):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = GuardedQueryService(self.store, Path(folder.name) / "guard.db")
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(**replies)
        self.copilot = Copilot(self.service, self.fake.llm)

    def app_messages(self, path, body, on_chunk=lambda text: None):
        """Call the whole app as a web server does, and see each piece at the moment it is sent."""
        cookie = f"{COOKIE}={Users(SECRET).new_cookie()}"
        scope = {"type": "http", "http_version": "1.1", "method": "POST", "path": f"/api/{path}", "raw_path": b"", "scheme": "http",
                 "query_string": b"", "root_path": "", "client": ("test", 1), "server": ("test", 80),
                 "headers": [(b"content-type", b"application/json"), (b"cookie", cookie.encode())]}
        sent, asked = [], False

        async def receive():
            nonlocal asked
            if asked:
                await asyncio.sleep(3600)
            asked = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
            elif message.get("body"):
                sent.append(message["body"].decode())
                on_chunk(sent[-1])

        asyncio.run(create_app(self.copilot, SECRET)(scope, receive, send))
        return [read(chunk) for chunk in sent]

    def test_steps_reach_the_page_before_the_work_is_done(self):
        self.start(small=[ON_METFORMIN], big=[specs(spec(drug="metformin"))])
        seen, real = threading.Event(), self.fake.llm._call
        waited = []

        def call(*args):        # the "AI" answers only once the page has been told that it is being asked
            waited.append(seen.wait(5))
            seen.clear()
            return real(*args)

        self.fake.llm._call = call
        messages = self.app_messages("ask", {"chat": CHAT, "question": "Who took metformin?"},
                                     lambda text: '"started"' in text and seen.set())
        self.assertEqual(waited, [True, True])
        self.assertEqual([(m["event"]["agent"], m["event"]["outcome"]) for m in messages[:-1]],
                         [("planner", "started"), ("planner", "ok"), ("vocabulary", "ok"), ("query", "started"), ("query", "ok")])
        self.assertEqual(messages[-1]["result"]["status"], "confirm")
        self.assertIn("no-transform", self.headers["cache-control"])
        self.assertIn("content-security-policy", self.headers)

    def test_the_final_trace_is_what_was_sent_live(self):
        self.start(small=[error(429, retry_after="1"), ON_METFORMIN], big=[says("?"), specs(spec(drug="metformin"))])
        live = []
        asked = self.copilot.ask("ana", CHAT, "Who took metformin?", live.append)
        done = self.copilot.reply("ana", CHAT, asked["id"], {"run": True}, live.append)
        self.assertEqual([e for e in live if e["outcome"] != "started"], done["trace"])
        self.assertEqual([(e["agent"], e["outcome"]) for e in done["trace"]], [
            ("planner", "rate_limited"), ("planner", "ok"), ("vocabulary", "ok"), ("query", "wrong_answer"), ("query", "ok"),
            ("rules", "ok"), ("guardian", "ok"), ("query_service", "ok")])
        self.assertEqual(done["trace"][0]["retry_in"], 1.0)
        self.assertTrue(all("ms" in e and "input" in e for e in done["trace"]))
        self.assertEqual([e["tokens_in"] for e in done["trace"] if e["outcome"] == "ok" and "model" in e], [100, 100, 100])

    def test_the_form_streams_too(self):
        self.start()
        messages = self.app_messages("count", {"spec": {"drug": "metformin"}})
        self.assertEqual([m["event"]["agent"] for m in messages[:-1]], ["rules", "query_service"])
        self.assertEqual(messages[-1]["result"]["counts"][0]["count"], 43)

    def test_a_refusal_leaves_no_number_in_the_stream(self):
        self.start()
        text = json.dumps(self.app_messages("count", {"spec": {"condition": DIABETES, "drug": "metformin",
                                                               "min_age_at_first_drug": 70}}))
        size = len(self.service._prepare({"condition": DIABETES, "drug": "metformin", "min_age_at_first_drug": 70})[1])
        self.assertTrue(0 < size < 10)
        self.assertIn("small_count", text)
        self.assertNotIn(f'"count": {size}', text)
        for patient in self.service._cohort({"drug": "metformin"}):
            self.assertNotIn(f'"{patient}"', text)

    def test_an_error_after_the_first_step_is_still_reported(self):
        for problem, shown in ((UserError("Pick one."), "Pick one."), (OSError("/secret/path"), CRASH)):
            def work(emit):
                emit({"agent": "rules"})
                raise problem

            async def collect():
                return [read(chunk) async for chunk in stream(work).body_iterator]

            if shown == CRASH:
                with self.assertLogs("copilot", "ERROR"):
                    messages = asyncio.run(collect())
            else:
                messages = asyncio.run(collect())
            self.assertEqual(messages, [{"event": {"agent": "rules"}}, {"error": shown}])

    def test_leaving_the_page_does_not_stop_the_work(self):
        left, finished = threading.Event(), threading.Event()

        def work(emit):
            emit({"agent": "rules"})
            left.wait(5)
            emit({"agent": "query_service"})
            finished.set()
            return {}

        async def look_and_leave():
            async for _ in stream(work).body_iterator:
                break

        asyncio.run(look_and_leave())
        left.set()
        self.assertTrue(finished.wait(5))

    def test_other_requests_pass_the_headers_untouched(self):
        seen = []

        async def inner(scope, receive, send):
            seen.append((scope["type"], send))

        asyncio.run(SafeHeaders(inner)({"type": "lifespan"}, None, "send"))
        self.assertEqual(seen, [("lifespan", "send")])


if __name__ == "__main__":
    unittest.main()
