"""Reading a question without AI: right, or left to the user. Never a guess, and never a silent omission."""
import unittest

from copilot.fallback import read
from copilot.vocab import Vocabulary

DIABETES, STROKE, A1C = "1", "2", "3"
VOCABULARY = Vocabulary({
    "condition": {DIABETES: "Diabetes", STROKE: "Stroke", "5": "Suspected lung cancer (situation)", "6": "Small cell carcinoma of lung (disorder)"},
    "drug": {d: d for d in ("metformin", "lisinopril")},
    "lab": {A1C: "Hemoglobin A1c (%)", "4": "Total Cholesterol (mg/dL)",
            "7": "Glucose in blood (mg/dL)", "8": "Glucose in serum or plasma (mg/dL)"}})


def lab(op, value, after=False, code=A1C):
    return {"lab": {"code": code, "op": op, "value": value, "after_first_drug": after}}


def ages(low=None, high=None):
    return {key: value for key, value in (("min_age_at_first_drug", low), ("max_age_at_first_drug", high)) if value is not None}


MET, DIA = {"drug": "metformin"}, {"condition": DIABETES}


class FallbackTests(unittest.TestCase):
    def test_understood(self):
        for question, *specs in [
                ("How many adults with diabetes who started metformin later had an HbA1c above 5.7%?",
                 {**DIA, **MET, **ages(18), **lab(">", 5.7, True)}),
                ("How many women have had a stroke?", {"condition": STROKE, "gender": "F"}),
                ("Compare men and women who took metformin.", {**MET, "gender": "F"}, {**MET, "gender": "M"}),
                ("Patients over 65 on metformin", {**MET, **ages(66)}),
                ("Patients 65 or older on metformin", {**MET, **ages(65)}),
                ("Patients younger than 40 on metformin", {**MET, **ages(None, 39)}),
                ("Women aged 40 to 60 on metformin", {**MET, "gender": "F", **ages(40, 60)}),
                ("Patients over 65 on metformin with HbA1c below 7", {**MET, **ages(66), **lab("<", 7)}),
                ("HbA1c below 7 and age above 50 on metformin", {**MET, **ages(51), **lab("<", 7)}),
                ("HbA1c at or above 6.5", lab(">=", 6.5)), ("HbA1c greater than or equal to 6.5 in men", {"gender": "M", **lab(">=", 6.5)}),
                ("HbA1c of 7% or more", lab(">=", 7)), ("HbA1c no more than 7", lab("<=", 7)), ("HbA1c > 7", lab(">", 7)),
                ("HbA1c >= 7", lab(">=", 7)), ("Diabetes patients with total cholesterol over 200 mg/dL", {**DIA, **lab(">", 200, code="4")})]:
            with self.subTest(question):
                reading = read(question, VOCABULARY)
                self.assertEqual((reading.specs, reading.unread), (specs, []))

    def test_left_to_the_user(self):
        for question in ["Diabetes patients who never took metformin", "Diabetes without metformin", "Diabetes or metformin",
                         "Metformin and lisinopril", "Patients with diabetes and stroke", "Patients with lung cancer", "Diabetes patients with a blood glucose above 126",
                         "High HbA1c", "HbA1c above 7 and below 9", "HbA1c between 7 and 9", "HbA1c above 7 and cholesterol above 200",
                         "What is the average age?", "And only the women?", "", "cholesterol over 1,400"]:
            with self.subTest(question):
                self.assertIsNone(read(question, VOCABULARY))

    def test_every_unused_word_is_reported(self):
        for question, spec, unread in [
                ("How many patients died after a stroke?", {"condition": STROKE}, ["died", "after"]),
                ("Women who took metformin after a stroke", {"condition": STROKE, **MET, "gender": "F"}, ["after"]),
                ("HbA1c above 7 before starting metformin", {**MET, **lab(">", 7)}, ["before"]),
                ("List the names of diabetes patients", DIA, ["List", "names"]),
                ("Retired patients with diabetes in Boston", DIA, ["Retired", "Boston"]),
                ("Cholesterol above 5 mmol/L", lab(">", 5, code="4"), ["mmol", "L"]),
                ("Patients who took more than 100 mg of metformin", MET, ["mg"]),
                ("Patients on metformin for more than 5 years", MET, [])]:       # describe.left_out reports the 5
            with self.subTest(question):
                reading = read(question, VOCABULARY)
                self.assertEqual((reading.specs, reading.unread), ([spec], unread))
