import { useEffect, useState } from "react";
import { history } from "./api.js";

const CHECKED = {
  rules: "privacy rules", rules_and_ai: "privacy rules and AI", rules_ai_down: "privacy rules (the AI was unavailable)",
  rules_ai_limit: "privacy rules (no AI checks were left)",
};
const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

/** Everything this visitor was told. It is what the guard compares every new answer with. */
export default function History() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { history().then(setData, (e) => setError(e.message)); }, []);

  if (error) return <p role="alert" className="warning">{error}</p>;
  if (!data) return <p role="status" className="note">Loading your history…</p>;
  const { entries, counts, ai } = data;

  return (
    <section className="history" aria-labelledby="history-title">
      <h2 id="history-title">Your privacy history</h2>
      <p>
        Every new answer is checked against the ones below, so that together they can't reveal a small group.
        Starting a new chat doesn't clear them.
      </p>
      <p>
        You can ask about {counts.left} more {counts.left === 1 ? "group" : "groups"} now
        {ai && <> and use the AI {ai.left} more {ai.left === 1 ? "time" : "times"}</>}. The limit
        is {counts.of} groups{ai && <> and {ai.of} uses of the AI</>} in 24 hours.
      </p>
      {entries.length === 0 ? <p>Nothing yet. <a href="#">Ask your first question</a></p> : (
        <ol>
          {entries.map((entry, i) => (
            <li key={i} className={entry.outcome === "counted" ? "told" : "told private"}>
              <p className="cohort">{entry.cohort}</p>
              <p className="result">
                {entry.outcome === "counted" ? <><strong>{entry.count.toLocaleString("en")}</strong> patients</> : <strong>Kept private</strong>}
              </p>
              {entry.reason && <p className="reason">{entry.reason[0].toUpperCase() + entry.reason.slice(1)}.</p>}
              <p className="note"><time dateTime={entry.at}>{when.format(new Date(entry.at))}</time>, checked by {CHECKED[entry.checked_by]}</p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
