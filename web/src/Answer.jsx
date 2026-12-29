import { useEffect, useRef } from "react";

const ONE_DOT_EACH = 300;

/** One dot per patient, or per ten patients for large groups. */
function Crowd({ count }) {
  const each = count > ONE_DOT_EACH ? 10 : 1;
  return (
    <div>
      <div className="crowd" aria-hidden="true">
        {Array.from({ length: Math.round(count / each) }, (_, i) => <i key={i} />)}
      </div>
      <p className="note">{each === 1 ? "Each dot is one patient." : "Each dot is ten patients."}</p>
    </div>
  );
}

/** Always the same size and look, so it says nothing about the number behind it. */
export function Curtain() {
  return <div className="curtain" aria-hidden="true" />;
}

function Count({ result, busy, onCount }) {
  return (
    <div className="count">
      <p className="cohort">{result.cohort}</p>
      {result.ok ? (
        <>
          <p className="number"><strong>{result.count.toLocaleString("en")}</strong> patients</p>
          <Crowd count={result.count} />
        </>
      ) : (
        <>
          <p className="number withheld">Kept private</p>
          <Curtain />
          <p className="reason">{result.reason[0].toUpperCase() + result.reason.slice(1)}.</p>
          {result.suggestions.length > 0 && (
            <div>
              <p>These broader groups can be counted now:</p>
              <ul>
                {result.suggestions.map(({ cohort, spec }) => (
                  <li key={cohort}><button className="quiet" disabled={busy} onClick={() => onCount(spec)}>{cohort}</button></li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

export default function Answer({ entry, busy, onCount }) {
  const item = useRef(null);
  // The form can be far below the answers, so bring a new one into view.
  useEffect(() => { item.current.focus(); }, []);

  return (
    <li className="answer" ref={item} tabIndex={-1}>
      {entry.question && <p className="asked">{entry.question}</p>}
      {entry.counts
        ? entry.counts.map((result, i) => <Count key={i} result={result} busy={busy} onCount={onCount} />)
        : <p>{entry.message}</p>}
      {entry.reviewed_by === "rules_ai_down" && (
        <p className="note">The AI privacy review wasn't available, so only the fixed privacy rules checked this.</p>
      )}
    </li>
  );
}
