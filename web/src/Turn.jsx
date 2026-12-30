import { useEffect, useRef } from "react";
import Answer from "./Answer.jsx";
import Trace from "./Trace.jsx";
import Waiting from "./Waiting.jsx";

/** What a step of the example attack showed, and the button for the next one. */
function Attack({ why, next, latest, busy, onAttack }) {
  return (
    <div className="attack">
      <p>{why}</p>
      {latest && (next
        ? <button disabled={busy} onClick={() => onAttack(next)}>Next: {next.say[0].toLowerCase() + next.say.slice(1)}</button>
        : <p>That was the last step. Now try your own question or filters.</p>)}
    </div>
  );
}

/** One question: what was asked, the answer or the reply it needs, and the steps beside it. */
export default function Turn({ turn, latest, busy, onReply, onEdit, onCount, onAttack }) {
  const item = useRef(null);
  const { doing, result, error, steps } = turn;
  const heading = turn.question ?? turn.title;
  useEffect(() => { item.current.scrollIntoView({ block: "nearest" }); }, [steps.length, result, error]);
  const waiting = result?.status === "choose" || result?.status === "confirm";

  return (
    <li className="turn" ref={item}>
      <div className="said">
        {heading && <h2>{heading}</h2>}
        {waiting && !turn.gone && <Waiting asked={result} busy={busy} onReply={onReply} onEdit={onEdit} />}
        {waiting && turn.gone && <p>Not counted.</p>}
        {result && !waiting && <Answer result={result} busy={busy} onCount={onCount} />}
        {result?.attack && <Attack {...result.attack} latest={latest} busy={busy} onAttack={onAttack} />}
        <p role="status" className="note">{turn.busy ? doing : ""}</p>
        {error && <p role="alert" className="warning">{error}</p>}
      </div>
      <Trace turn={turn} latest={latest} finished={!turn.busy && !(waiting && !turn.gone)} />
    </li>
  );
}
