import { download } from "./download.js";

const WHO = {
  planner: "Planner", vocabulary: "Term lookup", query: "Query agent", rules: "Guardian rules",
  guardian: "Guardian AI", query_service: "Query service", fallback: "Word matcher", calculator: "Calculator",
};
const DOING = { planner: "Reading the question", query: "Writing the filters", guardian: "Looking for privacy risks" };
const FAILED = {
  timeout: "No answer in time", rate_limited: "Too many requests", no_connection: "No connection",
  key_rejected: "The AI key was rejected", wrong_answer: "Sent an answer that failed the checks",
  skipped: "Skipped, because the AI didn't answer a moment ago",
};
const plural = (n, word) => `${n.toLocaleString("en")} ${word}${n === 1 ? "" : "s"}`;
const seconds = (ms) => (ms < 1 ? "under 1 ms" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);

/** What one step did, in plain words. */
function did({ agent, tool, outcome, output, retry_in }) {
  if (outcome === "started") return DOING[agent];
  if (agent === "rules") return outcome === "ok" ? "Allowed" : "Refused";
  if (agent === "query_service") return outcome === "ok" ? "Counted" : "Refused";
  if (agent === "calculator") return outcome === "ok" ? `Worked out the ${output.difference ? "difference" : "percentage"}` : "Showed no number";
  if (agent === "vocabulary") {
    if (outcome !== "ok") return "Found something the filters can't count";
    return output.flat().every((match) => match.sure) ? "Matched every term to the data" : "Found terms you need to choose";
  }
  if (tool === "saved_filters") return "Used the filters the AI wrote earlier";
  if (agent === "fallback") return outcome === "ok" ? "Set the filters without AI" : "Couldn't read the question without AI";
  if (outcome !== "ok") {
    return (FAILED[outcome] ?? "The AI service had an error") + (retry_in ? `, trying again in ${retry_in} s` : "");
  }
  if (agent === "guardian") return output.verdicts.every((v) => v.concern === "none") ? "No objection" : "Objected";
  if (agent === "query") return "Wrote the filters";
  return output.request === "count" ? `Found ${plural(output.steps.length, "group")} to count` : "Not a count of a group";
}

function look({ agent, outcome, output }) {
  if (outcome === "started") return "running";
  const guard = agent === "rules" || agent === "guardian";
  if (agent === "guardian" && outcome === "ok" && output.verdicts.some((v) => v.concern !== "none")) return "guard refused";
  if (agent === "rules" || agent === "query_service") return outcome === "ok" ? (guard ? "guard" : "counted") : "guard refused";
  if (agent === "calculator" && outcome !== "ok") return "guard refused";
  if (outcome !== "ok") return "failed";
  return guard ? "guard" : "";
}

function Json({ title, value }) {
  return value === undefined ? null : <><h4>{title}</h4><pre tabIndex={0}>{JSON.stringify(value, null, 2)}</pre></>;
}

function Step({ event, backup }) {
  const { agent, model, tool, input, output, problem, ms, tokens_in, tokens_out, outcome } = event;
  const facts = [backup && "backup model", ms !== undefined && seconds(ms), tokens_in !== undefined && plural(tokens_in + tokens_out, "token")];
  const line = <><b>{tool === "saved_filters" ? "Saved example" : WHO[agent]}</b> <small>{facts.filter(Boolean).join(", ")}</small> <span>{did(event)}</span></>;
  return (
    <li className={look(event)}>
      {outcome === "started" ? <div className="line">{line}</div> : (
        <details>
          <summary className="line">{line}</summary>
          <p className="note">{model ? `Model: ${model}` : `Tool: ${tool}`}</p>
          {problem && <p className="note">{problem}</p>}
          <Json title="Received" value={input} />
          <Json title="Returned" value={output} />
        </details>
      )}
    </li>
  );
}

/** Everything the agents did for one question, live while they work. */
export default function Trace({ turn, latest, finished }) {
  // A "started" step is only news until the next step arrives.
  const steps = turn.steps.filter((step, i) => step.outcome !== "started" || (turn.busy && i === turn.steps.length - 1));
  if (steps.length === 0) return null;
  const total = (key) => steps.reduce((sum, step) => sum + (step[key] ?? 0), 0);
  const tokens = total("tokens_in") + total("tokens_out");

  function save() {
    const { question = turn.title, result } = turn;
    const { trace, ...answer } = result ?? {};
    download("trace.json", "application/json", JSON.stringify({ question, answer, trace: steps }, null, 2));
  }

  return (
    <details className="trace" open={latest}>
      <summary>{plural(steps.length, "step")}, {seconds(total("ms"))}{tokens > 0 && `, ${plural(tokens, "token")}`}</summary>
      <ol>{steps.map((step, i) => (
        <Step key={i} event={step} backup={steps.find((s) => s.agent === step.agent).model !== step.model} />
      ))}</ol>
      {finished && <button className="quiet" onClick={save}>Download these steps (JSON)</button>}
    </details>
  );
}
