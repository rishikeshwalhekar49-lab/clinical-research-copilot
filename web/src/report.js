import { CHECKED, sentence } from "./words.js";

/** Text from outside, shown as it is: nothing in it can become a heading, a link or HTML. */
const plain = (text) => text.replace(/\s+/g, " ").trim().replace(/[\\`*_[\]<>#|~&]/g, "\\$&");
const number = (n) => n.toLocaleString("en");

export const inReport = ({ busy, result }) => !busy && Boolean(result?.message || (result?.status === "answered" && result.counts));

function answer({ question, title: step, result, steps }, i) {
  const { counts, difference, message, ignored = [], leaves_out = [], no_ai, saved, attack } = result;
  const title = `## ${i + 1}. ${question ?? step ? plain(question ?? step) : "Counted with the filter form"}`;
  if (!counts) return [title, `Not counted. ${plain(message)}`];

  const shown = ({ ok, count, code }) => (ok ? number(count) : code === "daily_limit" ? "Not counted" : "Kept private");
  const facts = [
    ...counts.filter(({ share }) => share).map(({ cohort, share }) =>
      `${plain(cohort)}: ${share.percent === null ? "" : `**${share.percent.toFixed(1)}%** `}${plain(share.text)}`),
    difference && `${difference.number === null ? "" : `**${number(difference.number)}** `}${plain(difference.text)}`,
    ...counts.filter(({ ok }) => !ok).map(({ cohort, reason }) => `${plain(cohort)}: ${plain(sentence(reason))}`),
    ignored.length > 0 && `Not included from the question: ${ignored.map(plain).join("; ")}.`,
    leaves_out.length > 0 && `The question says “${leaves_out.map(plain).join("” and “")}”. The counts are of the groups exactly as described above.`,
    no_ai && (saved ? `The AI was not available (${plain(no_ai)}). For this example question, the filters that it wrote earlier were used.`
      : `The question was read without AI, because ${plain(no_ai)}.`),
    attack && `Step of the example attack. ${plain(attack.why)}`,
  ].filter(Boolean);
  const models = [...new Set(steps.filter(({ model, outcome }) => model && outcome === "ok").map(({ model }) => model))];
  return [
    title,
    ["| Group | Patients |", "| --- | ---: |", ...counts.map((count) => `| ${plain(count.cohort)} | ${shown(count)} |`)].join("\n"),
    facts.map((fact) => `- ${fact}`).join("\n"),
    `Checked by ${CHECKED[result.reviewed_by]}.${models.length > 0 ? ` AI models used: ${models.map(plain).join(", ")}.` : ""}`,
    ["Exact filters:", "", "```json", ...counts.map(({ spec }) => JSON.stringify(spec)), "```"].join("\n"),
  ].filter(Boolean);
}

/** The whole chat as Markdown. It holds only what the page already showed, and no AI writes any of it. */
export function report(turns, { patients, smallest_group: smallest }, address, now = new Date()) {
  return [
    "# Patient counts",
    `Made with Clinical Research Copilot (${address}) on ${now.toISOString().slice(0, 16).replace("T", " ")} UTC.`,
    ...turns.filter(inReport).flatMap(answer),
    "## About these numbers",
    [
      `- The ${number(patients)} patients are synthetic. This is a research demo, not medical advice.`,
      `- Groups of fewer than ${smallest} patients are never shown. An answer is also kept private if it would reveal such a group together with earlier answers.`,
      "- “Took” means that the data has a prescription for the drug, and the first dose is the date of the first one. A lab limit is met if any recorded result meets it.",
      "- Code counted the patients, worked out the percentages and wrote this report. AI only helped to read the questions and to look for privacy risks.",
      "- Data: Synthea Coherent Data Set, MITRE, CC BY 4.0, https://registry.opendata.aws/synthea-coherent-data/, cleaned and with shifted dates.",
    ].join("\n"),
  ].join("\n\n") + "\n";
}
