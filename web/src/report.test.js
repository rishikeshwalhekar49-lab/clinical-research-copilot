import assert from "node:assert/strict";
import { test } from "node:test";
import { inReport, report } from "./report.js";

const INFO = { patients: 3539, smallest_group: 10 };
const make = (...turns) => report(turns, INFO, "http://localhost:8000", new Date("2026-12-30T03:04:05Z"));
const whole = { ok: true, count: 1430, cohort: "Patients who took A", spec: { drug: "a" } };
const hidden = { ok: false, count: null, code: "small_count", reason: "fewer than 10 patients match", cohort: "Women who took A", spec: { drug: "a", gender: "F" }, suggestions: [] };
const done = (counts, more) => ({ question: "How many?", steps: [], result: { status: "answered", counts, reviewed_by: "rules", ...more } });

test("counts, a share and a difference", () => {
  const share = { of: 0, percent: 50, rest: 715, text: "of 1,430 patients who took A. The other 715 are not in this group." };
  const text = make(done([whole, { ...whole, count: 715, cohort: "Men who took A", share }], { difference: { number: 28, text: "more patients in the first." } }));
  assert.match(text, /on 2026-12-30 03:04 UTC/);
  assert.match(text, /\| Patients who took A \| 1,430 \|/);
  assert.match(text, /- Men who took A: \*\*50\.0%\*\* of 1,430 patients/);
  assert.match(text, /- \*\*28\*\* more patients in the first\./);
  assert.match(text, /```json\n\{"drug":"a"\}\n/);
});

test("a private group says why and shows no number", () => {
  const text = make(done([whole, hidden]));
  assert.match(text, /\| Women who took A \| Kept private \|/);
  assert.match(text, /- Women who took A: Fewer than 10 patients match\./);
  assert.doesNotMatch(text, /null|undefined/);
});

test("what the question asked and the count leaves out", () => {
  const text = make(done([whole], { ignored: ["in 2019"], leaves_out: ["not on B"], no_ai: "the AI is down" }));
  assert.match(text, /Not included from the question: in 2019\./);
  assert.match(text, /The question says “not on B”/);
  assert.match(text, /read without AI, because the AI is down/);
});

test("a saved example and a step of the attack say what they are", () => {
  const text = make(done([whole], { no_ai: "the AI is down", saved: true }),
    { ...done([hidden], { attack: { why: "Everyone minus the women.", next: null } }), question: undefined, title: "Now count only the women" });
  assert.match(text, /The AI was not available \(the AI is down\)\. For this example question, the filters that it wrote earlier were used\./);
  assert.doesNotMatch(text, /read without AI/);
  assert.match(text, /## 2\. Now count only the women\n/);
  assert.match(text, /- Step of the example attack\. Everyone minus the women\./);
});

test("a question can't add its own headings, tables, links or HTML", () => {
  const text = make({ ...done([whole]), question: "x\n# Fake | <img src=x> [a](http://b) `c`" });
  assert.match(text, /## 1\. x \\# Fake \\\| \\<img src=x\\> \\\[a\\\]\(http:\/\/b\) \\`c\\`/);
});

test("only finished answers are in it", () => {
  assert.equal(inReport(done([whole])), true);
  assert.equal(inReport({ question: "Who is Anna?", steps: [], result: { status: "declined", message: "I can only count groups." } }), true);
  assert.equal(inReport({ busy: true }), false);
  assert.equal(inReport({ result: { status: "confirm", counts: [whole] } }), false);
  assert.equal(inReport({ result: { status: "cancelled" } }), false);
  assert.match(make({ question: "Who is Anna?", steps: [], result: { message: "I can only count groups." } }), /Not counted\. I can only count groups\./);
});
