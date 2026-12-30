import { useEffect, useRef, useState } from "react";

/** The two things the copilot asks before it counts: which term was meant, and whether the group is right. */
export default function Waiting({ asked, busy, onReply, onEdit }) {
  const heading = useRef(null);
  const [codes, setCodes] = useState([]);
  useEffect(() => {
    setCodes((asked.choices ?? []).map(({ options }) => (options.length === 1 ? options[0].code : null)));
    heading.current.focus({ preventScroll: true });
  }, [asked]);
  const choosing = asked.status === "choose";

  return (
    <section className="waiting" aria-busy={busy}>
      <h3 ref={heading} tabIndex={-1}>
        {choosing ? "Which one do you mean?" : asked.counts.length > 1 ? "Are these the right groups?" : "Is this the right group?"}
      </h3>

      {asked.no_ai && (
        <p>
          {asked.saved
            ? `The AI isn't available (${asked.no_ai}). For this example, the filters that it wrote earlier are used.`
            : `The AI couldn't read this (${asked.no_ai}), so the filters were set from the words in your question. Check them closely.`}
        </p>
      )}

      {choosing && asked.choices.map((choice, i) => (
        <fieldset key={choice.text} className="choice">
          <legend>You wrote “{choice.text}”</legend>
          {choice.options.map(({ code, label }) => (
            <label key={code} className="check">
              <input type="radio" name={`choice-${i}`} checked={codes[i] === code}
                onChange={() => setCodes(codes.map((old, j) => (j === i ? code : old)))} /> {label}
            </label>
          ))}
          {choice.more && <p className="note">There are more. If yours is missing, cancel and use a more exact name.</p>}
        </fieldset>
      ))}

      {!choosing && <ul className="groups">{asked.counts.map((c, i) => <li key={i}>{c.cohort}</li>)}</ul>}
      {!choosing && asked.also && <p>{asked.also}</p>}
      {!choosing && asked.ignored.length > 0 && (
        <p className="warning">These parts of your question are not included: {asked.ignored.join("; ")}.</p>
      )}

      {!choosing && asked.leaves_out.length > 0 && (
        <p className="warning">
          Your question says “{asked.leaves_out.join("” and “")}”. Check that the group above really leaves those patients out.
        </p>
      )}

      <div className="actions">
        <button disabled={busy || (choosing && codes.some((code) => !code))}
          onClick={() => onReply(choosing ? { codes } : { run: true })}>
          {choosing ? "Continue" : "Count patients"}
        </button>
        {!choosing && asked.counts.length === 1 && (
          <button className="quiet" disabled={busy} onClick={() => onEdit(asked.counts[0].spec)}>Change the filters</button>
        )}
        <button className="quiet" disabled={busy} onClick={() => onReply({ cancel: true })}>Cancel</button>
      </div>
    </section>
  );
}
