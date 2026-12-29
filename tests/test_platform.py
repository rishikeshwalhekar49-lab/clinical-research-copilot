"""Unit + end-to-end tests. Run: python -m unittest discover -s tests -v

They use only the made-up folder from cdp/badinputs.py, never real data.
"""
import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cdp import badinputs  # noqa: E402
from cdp.pipeline import LayoutError, Pipeline  # noqa: E402
from cdp.privacy import Pseudonymizer  # noqa: E402
from cdp.query import QueryService  # noqa: E402
from cdp.rules import RuleError, age_on, generic_drug_name, normalize_lab, parse_calendar_date  # noqa: E402
from cdp.verify import research_answer_from_raw  # noqa: E402

KEY = b"test-key-not-a-secret"


class RuleTests(unittest.TestCase):
    def test_dates_as_written(self):
        self.assertEqual(parse_calendar_date("2003-04-27T23:59:00Z"), dt.date(2003, 4, 27))
        self.assertEqual(parse_calendar_date("2001-04-22"), dt.date(2001, 4, 22))

    def test_impossible_dates(self):
        for bad in ["2019-02-30", "2099-01-01", "1850-01-01", "27/04/2003", ""]:
            with self.assertRaises(RuleError, msg=bad):
                parse_calendar_date(bad)

    def test_age_birthday_boundary(self):
        self.assertEqual(age_on(dt.date(1990, 6, 15), dt.date(2008, 6, 14)), 17)
        self.assertEqual(age_on(dt.date(1990, 6, 15), dt.date(2008, 6, 15)), 18)

    def test_generic_names(self):
        self.assertEqual(generic_drug_name("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"),
                         "metformin")
        self.assertEqual(generic_drug_name("Acetaminophen 325 MG / HYDROcodone Bitartrate 7.5 MG Oral Tablet"),
                         "acetaminophen / hydrocodone")
        self.assertEqual(generic_drug_name("Yaz 28 Day Pack"), "drospirenone / ethinyl estradiol")

    def test_units(self):
        self.assertAlmostEqual(normalize_lab("4548-4", 53, "mmol/mol", "%")[0], 7.0, places=1)
        self.assertEqual(normalize_lab("6768-6", 80, "[iU]/L", "U/L")[1], "U/L")
        with self.assertRaises(RuleError):
            normalize_lab("4548-4", 140, "mg/dL", "%")
        with self.assertRaises(RuleError):
            normalize_lab("4548-4", 57, "%", "%")


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.data = badinputs.build(Path(cls.tmp.name) / "data")
        cls.out = Path(cls.tmp.name) / "out"
        Pipeline(cls.data, cls.out, KEY, verbose=False).run()
        cls.db = sqlite3.connect(cls.out / "clinical.db")

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.tmp.cleanup()

    def test_every_planted_case_is_caught(self):
        for what, file, rule, _ in badinputs.CASES:
            n = self.db.execute("SELECT SUM(rows) FROM rule_counts WHERE source_file=? AND rule LIKE ?",
                                (file, rule + "%")).fetchone()[0]
            self.assertTrue(n, f"not caught: {what}")

    def test_rejects_are_logged_not_dropped(self):
        rows_in = 16 + 16 + 17 + 22
        stored = sum(self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                     for t in ("patients", "conditions", "medications", "observations"))
        audit = sqlite3.connect(self.out / "audit.db")
        rejected = audit.execute("SELECT COUNT(*) FROM rejects").fetchone()[0]
        audit.close()
        self.assertEqual(stored + rejected, rows_in)

    def test_reject_log_kept_out_of_research_store(self):
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("rejects", tables)

    def test_no_identifiers_in_output(self):
        blob = (self.out / "clinical.db").read_bytes()
        for i in range(1, 17):
            for needle in (badinputs.pid(i), f"Testfirst{i}", f"999-00-{i:04d}", f"{i} Fake Street"):
                self.assertNotIn(needle.encode(), blob)

    def test_research_answer_and_shift_invariance(self):
        self.assertEqual(QueryService(self.out / "clinical.db").research_question()["count"], 13)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            Pipeline(self.data, Path(t), KEY, date_shift=False, verbose=False).run()
            self.assertEqual(QueryService(Path(t) / "clinical.db").research_question()["count"], 13)

    def test_bad_layout_fails_loudly(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            with self.assertRaises(LayoutError):
                Pipeline(Path(t), Path(t) / "o", KEY, verbose=False).run()

    def test_pseudonyms_stable_and_keyed(self):
        a, b = Pseudonymizer(KEY), Pseudonymizer(b"other")
        self.assertEqual(a.pid("x"), a.pid("x"))
        self.assertNotEqual(a.pid("x"), b.pid("x"))
        shifts = {a.shift_years(f"p{i}") for i in range(500)}
        self.assertTrue(all(v % 4 == 0 and -200 <= v <= -20 for v in shifts))
        self.assertGreater(len(shifts), 30)

    def test_shift_never_changes_age_on_a_date(self):
        """Regression: the old +/-365-day shift turned 18 into 17 (born 1 Mar 2000, dose 1 Mar 2018, shift -1 day)."""
        import datetime as dt
        from cdp.rules import age_on
        pz = Pseudonymizer(KEY)
        for i in range(300):
            for birth, dose in ((dt.date(2000, 3, 1), dt.date(2018, 3, 1)),
                                (dt.date(2000, 2, 29), dt.date(2018, 2, 28)),
                                (dt.date(1996, 2, 29), dt.date(2014, 3, 1))):
                years = pz.shift_years(f"p{i}", birth)
                b, d = (dt.date.fromisoformat(pz.shift(x, years)) for x in (birth, dose))
                self.assertEqual(age_on(b, d), age_on(birth, dose))


class QueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        data = badinputs.build(Path(cls.tmp.name) / "data")
        Pipeline(data, Path(cls.tmp.name) / "out", KEY, verbose=False).run()
        cls.dbp = Path(cls.tmp.name) / "out" / "clinical.db"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_individual_filters_refused(self):
        self.assertTrue(QueryService(self.dbp).count({"patient_id": "x"})["refused"])

    def test_small_counts_refused_including_zero(self):
        svc = QueryService(self.dbp)
        self.assertTrue(svc.count({"condition": "44054006", "gender": "M"})["refused"])
        self.assertTrue(svc.count({"condition": "does-not-exist"})["refused"])

    def test_differencing_attack_refused(self):
        svc = QueryService(self.dbp)
        self.assertEqual(svc.research_question("eve")["count"], 13)
        spec = dict(badinputs.ATTACKS[-1][1])
        self.assertTrue(svc.count(spec, "eve")["refused"])

    def test_no_row_level_output(self):
        res = QueryService(self.dbp).research_question()
        self.assertEqual(set(res), {"ok", "count"})


class RawCrossCheck(unittest.TestCase):
    def test_naive_counter_is_fooled_by_bad_rows(self):
        # The naive raw counter has no unit rules, so T14's 140 mg/dL and
        # 57 % rows wrongly make T14 count: 14 instead of the correct 13.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            data = badinputs.build(Path(t))
            self.assertEqual(research_answer_from_raw(data), 14)


if __name__ == "__main__":
    unittest.main()
