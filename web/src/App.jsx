import { useEffect, useRef, useState } from "react";
import Answer, { Curtain } from "./Answer.jsx";
import FilterForm from "./FilterForm.jsx";
import Waiting from "./Waiting.jsx";
import { call } from "./api.js";

const EXAMPLES = [
  "How many adults with diabetes who started metformin later had an HbA1c above 5.7%?",
  "How many women have had a heart attack?",
  "Compare men and women who took lisinopril.",
];

export default function App() {
  const [start, setStart] = useState(null);
  const [question, setQuestion] = useState("");
  const [waiting, setWaiting] = useState(null);     // the copilot needs a reply before it can count
  const [answers, setAnswers] = useState([]);       // newest first
  const [busy, setBusy] = useState("");             // what is happening, in words
  const [error, setError] = useState("");
  const chat = useRef(crypto.randomUUID());

  useEffect(() => { call("start").then(setStart, (e) => setError(e.message)); }, []);

  async function run(doing, action) {
    setBusy(doing);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  const add = (entry) => setAnswers((old) => [{ ...entry, key: old.length }, ...old]);

  function show(result, asked) {
    if (result.status === "choose" || result.status === "confirm") return setWaiting({ ...result, question: asked });
    setWaiting(null);
    if (result.status !== "cancelled") add({ ...result, question: asked });
  }

  const ask = () => run("Reading your question…", async () => {
    show(await call("ask", { chat: chat.current, question }), question);
    setQuestion("");
  });
  const reply = (answer) => run(answer.codes ? "Setting the filters…" : "Checking privacy and counting…", async () => {
    show(await call("reply", { chat: chat.current, id: waiting.id, ...answer }), waiting.question);
  });
  const count = (spec) => run("Checking privacy and counting…", async () => {
    const { reviewed_by, trace, ...result } = await call("count", { spec });
    add({ counts: [result], reviewed_by });
  });

  return (
    <>
      <header>
        <h1>Clinical Research Copilot</h1>
        <p>Count patients who fit a description. If an answer could point to one person, it stays behind the curtain.</p>
      </header>

      <main>
        <div className="ask">
          {start?.ai && (
            <form onSubmit={(event) => { event.preventDefault(); ask(); }}>
              <label htmlFor="question"><h2>Ask in your own words</h2></label>
              <textarea id="question" rows="3" maxLength="500" required value={question}
                onChange={(event) => setQuestion(event.target.value)} />
              <button disabled={Boolean(busy)}>Read my question</button>
              <p className="note">An AI service reads your question, so don't type names or other patient details.</p>
              <ul className="examples">
                {EXAMPLES.map((text) => (
                  <li key={text}><button type="button" className="quiet" onClick={() => setQuestion(text)}>{text}</button></li>
                ))}
              </ul>
            </form>
          )}
          {start && (
            <>
              <h2>{start.ai ? "Or set the filters yourself" : "Set the filters"}</h2>
              {!start.ai && <p className="note">Asking in your own words needs an AI key, which isn't set up on this server.</p>}
              <FilterForm terms={start.terms} busy={Boolean(busy)} onCount={count} />
            </>
          )}
        </div>

        <div className="answers">
          <p role="status" className="status">{busy}</p>
          {error && <p role="alert" className="warning">{error}</p>}
          {waiting && <Waiting asked={waiting} busy={Boolean(busy)} onReply={reply} />}
          {answers.length > 0 && <ol aria-label="Answers, newest first">{answers.map((entry) => (
            <Answer key={entry.key} entry={entry} busy={Boolean(busy)} onCount={count} />
          ))}</ol>}
          {start && !waiting && answers.length === 0 && (
            <div className="legend">
              <h2>What you'll see</h2>
              <div className="crowd" aria-hidden="true">{Array.from({ length: 24 }, (_, i) => <i key={i} />)}</div>
              <p>A group of {start.smallest_group} or more is counted, with a dot for each patient.</p>
              <Curtain />
              <p>
                Smaller groups are kept private. So is any answer that, together with your earlier ones, would reveal
                a small group.
              </p>
            </div>
          )}
        </div>
      </main>

      <footer>The patients are synthetic. This is a research demo, not medical advice.</footer>
    </>
  );
}
