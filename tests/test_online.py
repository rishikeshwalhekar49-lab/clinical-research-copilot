"""The history and the store on a server whose disk does not last.

The history tests run with a made-up log, and again with a real Postgres if TEST_DATABASE_URL names an EMPTY TEST
database: its tables are deleted.
"""
import gzip
import os
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import psycopg
from fastapi.testclient import TestClient

from copilot import guard_state, online, server, serving
from copilot.api import create_app
from copilot.flow import Copilot
from copilot.guard import GuardedQueryService
from copilot.guard_state import HistoryDown
from copilot.limits import Limits
from tests.clinic import build_store
from tests.fake_groq import FakeGroq

URL = os.environ.get("TEST_DATABASE_URL", "")
METFORMIN, YOUNGER = {"drug": "metformin"}, {"drug": "metformin", "max_age_at_first_drug": 60}      # 43 and 40 patients


class MadeUpLog:
    """Behaves like GuardLog, with a list that all servers of one test share."""

    def __init__(self, shared):
        self.rows, self.lock, self.down = shared.rows, shared.lock, None

    def begin(self, seen):
        if self.down == "begin" or not self.lock.acquire(timeout=5):
            raise HistoryDown()
        return [(number, *row) for number, row in enumerate(self.rows, 1) if number > seen]

    def save(self, changes):
        if self.down == "save":
            raise HistoryDown()
        self.rows += [(name, list(values)) for name, values in changes]
        self.lock.release()
        return len(self.rows) if changes else None

    def undo(self):
        if self.lock.locked():
            self.lock.release()

    def close(self):
        pass


class StoreCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.full = build_store(Path(cls.tmp.name))
        cls.store = serving.build(cls.full, Path(cls.tmp.name) / "serving.db")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def server(self, store=None, **settings):
        """A server that just started: its own disk is empty."""
        service = GuardedQueryService(store or self.store, ":memory:", log=self.log(), **settings)
        self.addCleanup(service.close)
        return service


class HistoryTests(StoreCase):
    def setUp(self):
        self.shared = mock.Mock(rows=[], lock=threading.Lock())

    def log(self):
        return MadeUpLog(self.shared)

    def saved(self):
        return [name for name, _ in self.shared.rows]

    def fail(self, service, when):
        service.state._log.down = when

    def test_a_restart_forgets_nothing(self):
        first = self.server()
        self.assertEqual(first.count(METFORMIN, "ana")["count"], 43)
        first.veto({"gender": "F"}, "ana", "asks about one person")
        limits = Limits(ai=2)
        for user in ("ana", "ana", "ben"):
            self.assertIsNone(first.state.take_ai(user, limits))
        first.state.give_back_ai("ben")
        second = self.server()
        self.assertEqual(second.count(YOUNGER, "ana")["code"], "too_close")
        self.assertEqual(second.count({"gender": "F"}, "ana")["code"], "guardian")
        self.assertEqual((second.state.ai_left("ana", limits)[0], second.state.ai_left("ben", limits)[0]), (0, 2))
        self.assertEqual(second.state.decisions("ana", 9)[-1]["count"], 43)
        self.assertEqual(second.count(YOUNGER, "ben")["count"], 40, "another user has another history")
        third = self.server()
        for user in ("ana", "ben"):
            self.assertEqual(third.state.decisions(user, 9), second.state.decisions(user, 9))
            self.assertEqual(third.state.history(user), second.state.history(user))

    def test_expired_ai_questions_come_back_on_every_server(self):
        first, now = self.server(), guard_state._now
        first.state.take_ai("ana", Limits(ai=1))
        with mock.patch.object(guard_state, "_now", lambda shift=timedelta(): now(shift + timedelta(days=1, minutes=1))):
            self.assertIsNone(first.state.take_ai("ana", Limits(ai=1)))
            self.assertIsNotNone(self.server().state.take_ai("ana", Limits(ai=1)))

    def test_half_of_an_attack_on_each_of_two_servers(self):
        old, new = self.server(), self.server()
        self.assertTrue(old.count(METFORMIN, "ana")["ok"])
        self.assertEqual(new.count(YOUNGER, "ana")["code"], "too_close")
        self.assertTrue(new.count(YOUNGER, "ben")["ok"])
        self.assertEqual(old.count(METFORMIN, "ben")["code"], "too_close")

    def test_both_halves_at_the_same_moment(self):
        for user in map(str, range(8)):
            servers, results, ready = (self.server(), self.server()), [], threading.Barrier(2)

            def ask(service, spec):
                ready.wait()
                results.append(service.count(spec, user)["ok"])

            threads = [threading.Thread(target=ask, args=pair) for pair in zip(servers, (METFORMIN, YOUNGER))]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(sorted(results), [False, True])

    def test_no_answer_unless_it_is_saved(self):
        for when in ("begin", "save"):
            with self.subTest(when):
                service, user, before = self.server(), when, self.saved()
                self.fail(service, when)
                with self.assertRaises(HistoryDown):
                    service.count(METFORMIN, user)
                self.assertEqual((service.state.history(user), service.state.decisions(user, 9), self.saved()), ([], [], before))
                self.fail(service, None)
                self.assertEqual(service.count(METFORMIN, user)["count"], 43)
                self.assertEqual(self.server().state.decisions(user, 9)[0]["count"], 43)

    def test_the_visitor_is_told(self):
        service = self.server()
        client = TestClient(create_app(Copilot(service, FakeGroq().llm), b"x" * 40), raise_server_exceptions=False)
        client.get("/api/start")
        self.fail(service, "save")
        with self.assertLogs("copilot", "ERROR"):
            answer = client.post("/api/count", json={"spec": METFORMIN})
            asked = client.post("/api/ask", json={"chat": "chat-0001", "question": "Who took metformin?"})
        for response in (answer, asked):
            self.assertIn("nothing is counted", response.text)
            self.assertNotIn("43", response.text)
        self.fail(service, None)
        self.assertIn('"count": 43', client.post("/api/count", json={"spec": METFORMIN}).text)

    def test_the_visitor_is_told_halfway_through_an_answer_too(self):
        service = self.server()
        app = create_app(copilot := Copilot(service, FakeGroq().llm), b"x" * 40)

        def count(user, spec, emit):
            emit({"agent": "guardian"})
            self.fail(service, "save")
            return service.count(spec, user)

        copilot.count = count
        client = TestClient(app)
        client.get("/api/start")
        with self.assertLogs("copilot", "ERROR"):
            answer = client.post("/api/count", json={"spec": METFORMIN})
        self.assertEqual(answer.status_code, 200)
        self.assertIn("nothing is counted", answer.text)

    def test_what_changes_nothing_is_not_saved(self):
        service = self.server()
        service.count(METFORMIN, "ana")
        self.assertEqual(self.saved(), ["store", "answered", "decided"])
        service.count(METFORMIN, "ana")
        service.check(YOUNGER, "ana")
        self.server()
        self.assertEqual(self.saved(), ["store", "answered", "decided"])

    def test_a_different_patient_store_is_rejected(self):
        self.server().count(METFORMIN, "ana")
        with tempfile.TemporaryDirectory() as folder:
            other = build_store(Path(folder), key=b"another-key")
            with self.assertRaisesRegex(RuntimeError, "different patient store"):
                GuardedQueryService(other, ":memory:", log=self.log())


@unittest.skipUnless(URL, "needs TEST_DATABASE_URL")
class PostgresTests(HistoryTests):
    def setUp(self):
        self.sql("DROP TABLE IF EXISTS store_parts, guard_log")

    def sql(self, text):
        with psycopg.connect(URL, autocommit=True) as db:
            found = db.execute(text)
            return found.fetchall() if found.description else None

    def log(self):
        return online.GuardLog(URL)

    def saved(self):
        return [name for name, in self.sql("SELECT change FROM guard_log ORDER BY id")]

    def fail(self, service, when):
        log = service.state._log
        if when == "begin":
            log.undo()
            log._url = "postgresql://nobody@127.0.0.1:1/none"
        elif when == "save":        # the connection breaks between the question and the answer
            begin = log.begin

            def broken(seen):
                rows = begin(seen)
                self.cut()
                return rows

            log.begin = broken
        else:
            log._url = URL
            log.__dict__.pop("begin", None)

    def cut(self):
        self.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND datname = current_database()")

    def test_a_connection_lost_while_idle_is_replaced(self):
        service = self.server()
        service.count(METFORMIN, "ana")
        self.cut()
        self.assertEqual(service.count(YOUNGER, "ana")["code"], "too_close")

    def test_a_server_that_hangs_does_not_block_the_others_for_long(self):
        service = self.server()
        with psycopg.connect(URL) as other, mock.patch.object(online, "SETTINGS", "-c lock_timeout=100ms"):
            service.state._log.undo()
            other.execute("SELECT pg_advisory_xact_lock(%s)", (online.ONE_AT_A_TIME,))
            with self.assertRaises(HistoryDown):
                service.count(METFORMIN, "ana")

    def test_the_log_holds_no_patient_id(self):
        service = self.server()
        service.count(METFORMIN, "ana")
        everything = str(self.sql("SELECT change, fields, encode(cohort, 'hex') FROM guard_log"))
        ids = [pid for pid, in service.db.execute("SELECT patient_id FROM patients")]
        self.assertFalse([pid for pid in ids if pid in everything])

    def test_the_store_goes_there_and_back(self):
        target = Path(self.tmp.name) / "copy.db"
        with self.assertRaisesRegex(online.OnlineError, "no patient store yet"):
            online.load_store(URL, target)
        for _ in range(2):      # uploading again replaces it
            online.save_store(URL, self.store)
        self.assertEqual(online.load_store(URL, target).read_bytes(), self.store.read_bytes())
        self.sql("UPDATE store_parts SET data = substring(data FROM 1 FOR 1000)")
        with self.assertRaises((EOFError, gzip.BadGzipFile)):
            online.load_store(URL, target)

    def test_uploads_that_are_refused(self):
        with self.assertRaisesRegex(online.OnlineError, "not the small store"):
            online.save_store(URL, self.full)       # it has race, deaths and rare conditions
        online.save_store(URL, self.store)
        self.server()
        online.save_store(URL, self.store)
        with tempfile.TemporaryDirectory() as folder:
            other = serving.build(build_store(Path(folder), key=b"another-key"), Path(folder) / "serving.db")
            with self.assertRaisesRegex(online.OnlineError, "different patient store"):
                online.save_store(URL, other)
        self.assertTrue(online.load_store(URL, Path(self.tmp.name) / "copy.db").exists(), "the old store stays")

    def test_the_server_starts_from_the_database_alone(self):
        online.save_store(URL, self.store)
        with mock.patch.dict(os.environ, {"DATABASE_URL": URL, "GUARD_DB": "/nowhere/guard.db", "STORE_DB": "/nowhere"}):
            for expected in ("counted", "too_close"):
                service = server.open_service(on_render=True)
                service.count(METFORMIN if expected == "counted" else YOUNGER, "ana")
                self.assertEqual(service.state.decisions("ana", 1)[0]["outcome"], expected)
                service.close()


class SettingsTests(unittest.TestCase):
    def test_render_never_falls_back_to_its_own_disk(self):
        with mock.patch.dict(os.environ, {"DATABASE_URL": " "}), self.assertRaisesRegex(SystemExit, "DATABASE_URL"):
            server.open_service(on_render=True)

    def test_a_password_is_never_shown(self):
        for url in ("postgres//ana:secret-pw@host/db", "postgresql://ana:secret-pw@127.0.0.1:1/db", "postgresql://ana:secret-pw@[host/db"):
            with self.subTest(url), mock.patch.dict(os.environ, {"DATABASE_URL": url}):
                with self.assertRaises(SystemExit) as stopped:
                    server.open_service(on_render=True)
                self.assertNotIn("secret-pw", str(stopped.exception))

    def test_the_upload_asks_again_until_it_works(self):
        inside = "postgresql://ana:secret-pw@dpg-x-a/db"
        outside = "postgresql://ana:secret-pw@dpg-x-a.oregon-postgres.render.com/db"
        with mock.patch("getpass.getpass", side_effect=["", "hello", inside, outside + outside, outside, f" {outside} "]), \
                mock.patch.object(online, "save_store", side_effect=[psycopg.OperationalError("no route for secret-pw"), 14 * 2**20]) as save, \
                mock.patch("builtins.print") as shown:
            online.main()
        self.assertEqual([call.args[0] for call in save.call_args_list], [outside, outside], "a wrong address is never tried")
        text = " ".join(str(call.args[0]) for call in shown.call_args_list)
        for expected in ("not a database address", "Internal Database URL", "pasted more than once", "no route for [hidden]",
                         "Uploaded 14 MB."):
            self.assertIn(expected, text)
        self.assertNotIn("secret-pw", text)

    def test_connections_to_other_computers_are_encrypted(self):
        for url, mode in (("postgresql://a:b@dpg-x-a/db", "require"), ("postgresql://a:b@dpg-x.oregon-postgres.render.com/db", "require"),
                          ("postgresql://a@db.example/db?sslmode=verify-full", None), ("postgresql://a@127.0.0.1/db", None)):
            with self.subTest(url), mock.patch.object(psycopg, "connect") as connect:
                online.connect(url)
                self.assertEqual(connect.call_args.kwargs.get("sslmode"), mode)


if __name__ == "__main__":
    unittest.main()
