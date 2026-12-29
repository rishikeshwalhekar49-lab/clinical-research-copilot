import { useEffect, useRef } from "react";
import Answer from "./Answer.jsx";
import Trace from "./Trace.jsx";
import Waiting from "./Waiting.jsx";

/** One question: what was asked, the answer or the reply it needs, and the steps beside it. */
export default function Turn({ turn, latest, busy, onReply, onEdit, onCount }) {
  const item = useRef(null);
  const { question, doing, result, error, steps } = turn;
  useEffect(() => { item.current.scrollIntoView({ block: "nearest" }); }, [steps.length, result, error]);
  const waiting = result?.status === "choose" || result?.status === "confirm";

  return (
    <li className="turn" ref={item}>
      <div className="said">
        {question && <h2>{question}</h2>}
        {waiting && !turn.gone && <Waiting asked={result} busy={busy} onReply={onReply} onEdit={onEdit} />}
        {waiting && turn.gone && <p>Not counted.</p>}
        {result && !waiting && <Answer result={result} busy={busy} onCount={onCount} />}
        <p role="status" className="note">{turn.busy ? doing : ""}</p>
        {error && <p role="alert" className="warning">{error}</p>}
      </div>
      <Trace turn={turn} latest={latest} finished={!turn.busy && !(waiting && !turn.gone)} />
    </li>
  );
}
