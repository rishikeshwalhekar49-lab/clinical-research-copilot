"""The web API with a made-up clinic and a fake Groq."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from copilot import serving
from copilot.api import COOKIE, CRASH, Users, create_app
from copilot.flow import Copilot
from copilot.guard import GuardedQueryService
from copilot.llm import LLM
from tests.clinic import DIABETES, RARE, build_store
from tests.fake_groq import FakeGroq, error, says
from tests.test_flow import ON_METFORMIN, spec, specs

SECRET = b"a-test-secret-that-is-long-enough-1234"
CHAT = "chat-0001"


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.full = build_store(Path(cls.tmp.name))
        cls.store = serving.build(cls.full, Path(cls.tmp.name) / "serving.db")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard_file = Path(folder.name) / "guard.db"
        self.serve()

    def serve(self, small=(), big=(), spare=()):
        self.service = GuardedQueryService(self.store, self.guard_file)
        self.addCleanup(self.service.close)
        self.fake = FakeGroq(small=small, big=big, spare=spare)
        self.app = create_app(Copilot(self.service, self.fake.llm), SECRET)
        self.ana = self.visitor()

    def visitor(self):
        client = TestClient(self.app, raise_server_exceptions=False)
        self.assertEqual(client.get("/api/start").status_code, 200)
        return client

    def messages(self, answer):
        self.assertEqual(answer.status_code, 200, answer.text)
        return [json.loads(line.removeprefix("data: ")) for line in answer.text.split("\n\n") if line]

    def result(self, answer):
        return self.messages(answer)[-1]["result"]

    def post(self, client, path, **body):
        return client.post(f"/api/{path}", json=body)

    def count(self, client, **filters):
        return self.result(self.post(client, "count", spec=filters))["counts"][0]

    def test_question_to_count(self):
        self.serve([ON_METFORMIN], [specs(spec(drug="metformin"))])
        asked = self.result(self.post(self.ana, "ask", chat=CHAT, question="Who took metformin?"))
        self.assertEqual(asked["status"], "confirm")
        done = self.result(self.post(self.ana, "reply", chat=CHAT, id=asked["id"], run=True))
        self.assertEqual(done["counts"][0]["count"], 43)

    def test_the_form_counts_without_ai(self):
        self.assertEqual(self.count(self.ana, drug="metformin")["count"], 43)
        self.assertEqual(self.fake.requests, [])

    def test_the_guard_knows_the_user_across_chats_and_restarts(self):
        self.count(self.ana, drug="metformin")
        cookies = dict(self.ana.cookies)
        self.serve()
        back = TestClient(self.app, cookies=cookies)
        self.assertEqual(back.get("/api/start").headers.get("set-cookie"), None)
        self.assertEqual(self.count(back, drug="metformin", gender="F")["code"], "too_close")
        self.assertEqual(self.count(self.visitor(), drug="metformin", gender="F")["count"], 43)

    def test_no_answers_without_a_valid_cookie(self):
        good = self.ana.cookies[COOKIE]
        other = Users(b"another-secret-that-is-long-enough-999").new_cookie()
        for cookie in (None, "", "x", good[:-1], "0" * 32 + good[32:], good.split(".")[0], other, "é.é"):
            headers = {} if cookie is None else {"cookie": f"{COOKIE}={cookie}".encode()}
            for path, body in (("count", {"spec": {"drug": "metformin"}}), ("ask", {"chat": CHAT, "question": "q"}),
                               ("reply", {"chat": CHAT, "id": "x", "run": True})):
                with self.subTest(cookie=cookie, path=path):
                    answer = TestClient(self.app).post(f"/api/{path}", json=body, headers=headers)
                    self.assertEqual(answer.status_code, 401)

    def test_cookie_flags(self):
        for https in (False, True):
            app = create_app(Copilot(self.service, self.fake.llm), SECRET, https=https)
            cookie = TestClient(app).get("/api/start").headers["set-cookie"].lower()
            self.assertIn("httponly", cookie)
            self.assertIn("samesite=lax", cookie)
            self.assertEqual("secure" in cookie, https)

    def test_another_user_cannot_answer_my_question(self):
        self.serve([ON_METFORMIN], [specs(spec(drug="metformin"))])
        asked = self.result(self.post(self.ana, "ask", chat=CHAT, question="Who took metformin?"))
        body = {"chat": CHAT, "id": asked["id"], "run": True}
        self.assertEqual(self.visitor().post("/api/reply", json=body).status_code, 410)
        self.assertEqual(self.ana.post("/api/reply", json=body).status_code, 200)
        self.assertEqual(self.ana.post("/api/reply", json=body).status_code, 410)

    def test_one_question_at_a_time_in_a_chat(self):
        entered, release = threading.Event(), threading.Event()
        self.serve([ON_METFORMIN], [specs(spec(drug="metformin"))])
        real = self.fake.llm.ask

        def slow(*args, **kwargs):
            entered.set()
            release.wait(5)
            return real(*args, **kwargs)

        with mock.patch.object(self.fake.llm, "ask", slow):
            first = []
            body = {"chat": CHAT, "question": "Who took metformin?"}
            thread = threading.Thread(target=lambda: first.append(self.ana.post("/api/ask", json=body)))
            thread.start()
            entered.wait(5)
            second = TestClient(self.app, cookies=dict(self.ana.cookies)).post("/api/ask", json=body)
            release.set()
            thread.join()
        self.assertEqual((second.status_code, self.result(first[0])["status"]), (409, "confirm"))

    def test_bad_requests_are_explained_without_details(self):
        for path, body, message in [
                ("count", {"spec": {}}, "non-empty"), ("count", {"spec": {"patient_id": "x"}}, "individual-level"),
                ("count", {"spec": {"condition": RARE}}, "vocabulary"), ("count", {}, "expected form"),
                ("count", {"spec": {"drug": "metformin"}, "user": "eve"}, "expected form"),
                ("ask", {"chat": CHAT, "question": " "}, "Write a question"), ("ask", {"chat": "x", "question": "q"}, "form"),
                ("reply", {"chat": CHAT, "id": "x", "run": True}, "no longer waiting")]:
            with self.subTest(body=body):
                answer = self.ana.post(f"/api/{path}", json=body)
                self.assertIn(answer.status_code, (410, 422))
                self.assertIn(message, answer.json()["message"])

    def test_a_crash_shows_no_details(self):
        with mock.patch.object(self.service, "_remember", side_effect=OSError("/secret/path is full")):
            with self.assertLogs("copilot", "ERROR"):
                answer = self.post(self.ana, "count", spec={"drug": "metformin"})
        self.assertEqual(self.messages(answer)[-1], {"error": CRASH})
        self.assertNotIn("secret", answer.text)

    def test_start_offers_terms_but_no_counts_or_rare_terms(self):
        start = self.ana.get("/api/start")
        self.assertEqual(start.json()["terms"]["drug"], [{"code": d, "label": d} for d in ("lisinopril", "metformin")])
        for hidden in (RARE, "Rare thing", "43", "15"):
            self.assertNotIn(f'"{hidden}"', start.text)
        self.assertEqual(start.headers["cache-control"], "no-store, no-transform")
        self.assertIn("frame-ancestors 'none'", start.headers["content-security-policy"])

    def test_without_a_key_the_page_is_told(self):
        app = create_app(Copilot(self.service, LLM(None, {"planner": ["m"]})), SECRET)
        client = TestClient(app)
        self.assertIs(client.get("/api/start").json()["ai"], False)
        self.assertEqual(self.result(self.post(client, "ask", chat=CHAT, question="q"))["status"], "no_ai")

    def test_the_serving_store_gives_the_same_patients_and_holds_less(self):
        with GuardedQueryService(self.full, self.guard_file) as full:
            for filters in ({"drug": "metformin"}, {"condition": DIABETES, "drug": "metformin", "min_age_at_first_drug": 40},
                            {"lab": {"code": "4548-4", "op": ">", "value": 5.7, "after_first_drug": True}, "drug": "metformin"}):
                self.assertEqual(full._prepare(filters), self.service._prepare(filters))
        rare = "SELECT COUNT(*) FROM conditions WHERE snomed_code = ?"
        self.assertEqual(self.service.db.execute(rare, (RARE,)).fetchone(), (0,))
        self.assertNotIn(b"Rare thing", self.store.read_bytes())
        with self.assertRaisesRegex(RuntimeError, "build it again"):
            GuardedQueryService(self.store, self.guard_file, k=20)


if __name__ == "__main__":
    unittest.main()
