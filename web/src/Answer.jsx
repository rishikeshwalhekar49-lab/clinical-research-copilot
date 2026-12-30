import { useEffect, useRef } from "react";
import { sentence } from "./words.js";

const ONE_DOT_EACH = 300;

function Crowd({ count, each }) {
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

/** A percentage or a difference, or why there is none. */
function WorkedOut({ number, text }) {
  return number === null ? <p className="note">{text}</p> : <p className="worked-out"><strong>{number}</strong> {text}</p>;
}

function Count({ result, each, busy, onCount }) {
  return (
    <div className="count">
      <p className="cohort">{result.cohort}</p>
      {result.ok ? (
        <>
          <p className="number"><strong>{result.count.toLocaleString("en")}</strong> patients</p>
          <Crowd count={result.count} each={each} />
          {result.share && <WorkedOut number={result.share.percent === null ? null : `${result.share.percent.toFixed(1)}%`} text={result.share.text} />}
        </>
      ) : (
        <>
          <p className="number withheld">{result.code === "daily_limit" ? "Not counted" : "Kept private"}</p>
          {result.code !== "daily_limit" && <Curtain />}
          <p className="reason">{sentence(result.reason)}</p>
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

export default function Answer({ result, busy, onCount }) {
  const item = useRef(null);
  useEffect(() => { item.current.focus({ preventScroll: true }); }, []);
  // One scale for the whole answer, so groups that are being compared can be compared by eye.
  const each = Math.max(0, ...(result.counts ?? []).map(({ count }) => count ?? 0)) > ONE_DOT_EACH ? 10 : 1;

  return (
    <div className="answer" ref={item} tabIndex={-1}>
      {result.counts?.map((count, i) => <Count key={i} result={count} each={each} busy={busy} onCount={onCount} />)}
      {result.difference && (
        <WorkedOut number={result.difference.number === null ? null : result.difference.number.toLocaleString("en")} text={result.difference.text} />
      )}
      {result.message && <p>{result.message}</p>}
      {result.status === "cancelled" && <p>Cancelled. Nothing was counted.</p>}
      {result.reviewed_by === "rules_ai_limit" && (
        <p className="note">You have no AI checks left today, so only the fixed privacy rules checked this.</p>
      )}
      {result.reviewed_by === "rules_ai_down" && (
        <p className="note">The AI privacy review wasn't available, so only the fixed privacy rules checked this.</p>
      )}
    </div>
  );
}
