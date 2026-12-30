import { useEffect, useRef, useState } from "react";
import { Curtain } from "./Answer.jsx";
import FilterForm from "./FilterForm.jsx";
import History from "./History.jsx";
import Turn from "./Turn.jsx";
import { run, start } from "./api.js";
import { download } from "./download.js";
import { inReport, report } from "./report.js";

const COUNTING = "Checking privacy and counting…";

export default function App() {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState("");
  const [chat, setChat] = useState(() => ({ id: crypto.randomUUID(), first: true }));
  const [turns, setTurns] = useState([]);       // oldest first
  const [byFilters, setByFilters] = useState(false);
  const [question, setQuestion] = useState("");
  const [filters, setFilters] = useState({ version: 0, spec: {} });     // a new version fills the form again
  const [page, setPage] = useState(location.hash);
  const next = useRef(0);

  useEffect(() => {
    start().then((got) => { setInfo(got); setByFilters(!got.ai); }, (e) => setError(e.message));
  }, []);

  useEffect(() => {
    const go = () => { setPage(location.hash); scrollTo(0, 0); };
    addEventListener("hashchange", go);
    return () => removeEventListener("hashchange", go);
  }, []);
  const history = page === "#history";

  const busy = turns.some((turn) => turn.busy);
  const change = (key, how) => setTurns((old) => old.map((turn) => (turn.key === key ? { ...turn, ...how(turn) } : turn)));

  async function work(key, path, body) {
    try {
      const result = await run(path, body, (step) => change(key, (turn) => ({ steps: [...turn.steps, step] })));
      change(key, () => ({ busy: false, result, steps: result.trace }));
      if (result.status === "no_ai") setByFilters(true);
    } catch (e) {
      // 410: the server is no longer waiting for this reply, so stop offering it.
      change(key, (turn) => ({ busy: false, error: e.message, gone: turn.gone || e.status === 410 }));
      if (path === "ask") setQuestion((typed) => typed || body.question);
    }
  }

  function add(turn, path, body) {
    const key = next.current++;
    setTurns((old) => [
      // A new question replaces one that still waits for a reply. The filters don't.
      ...old.map((other) => (turn.question ? { ...other, gone: true } : other)),
      { key, steps: [], busy: true, ...turn },
    ]);
    work(key, path, body);
  }

  function ask(text) {
    setQuestion("");
    add({ question: text, doing: "Reading your question…" }, "ask", { chat: chat.id, question: text });
  }
  const count = (spec) => add({ doing: COUNTING }, "count", { spec });
  function attack({ step, say, new_chat }) {
    if (new_chat) setChat({ id: crypto.randomUUID() });
    add({ title: say, doing: COUNTING }, "attack", { step });
  }
  function reply(turn, answer) {
    const doing = answer.cancel ? "Cancelling…" : answer.codes ? "Setting the filters…" : COUNTING;
    change(turn.key, () => ({ busy: true, error: "", doing }));
    work(turn.key, "reply", { chat: chat.id, id: turn.result.id, ...answer });
  }

  const saveReport = () => download(`patient-counts-${new Date().toISOString().slice(0, 10)}.md`, "text/markdown;charset=utf-8",
    report(turns, info, location.origin));

  function edit(turn, spec) {
    reply(turn, { cancel: true });
    setFilters(({ version }) => ({ version: version + 1, spec }));
    setByFilters(true);
  }

  return (
    <>
      <header>
        <div>
          <h1>Clinical Research Copilot</h1>
          <p>Count patients who fit a description. If an answer could point to one person, it stays behind the curtain.</p>
        </div>
        <nav>
          {info && (history ? <a href="#">Back to your questions</a> : <a href="#history">Privacy history</a>)}
          {turns.some(inReport) && !history && <button className="quiet" disabled={busy} onClick={saveReport}>Download report</button>}
          {turns.length > 0 && !history && (
            <button className="plain" disabled={busy} onClick={() => { setTurns([]); setChat({ id: crypto.randomUUID() }); }}>
              New chat
            </button>
          )}
        </nav>
      </header>

      {history && <main>{info ? <History /> : error && <p role="alert" className="warning">{error}</p>}</main>}
      <main hidden={history}>
        {error && <p role="alert" className="warning">{error}</p>}

        {turns.length === 0 && !chat.first && (
          <p className="warning">This is a new chat, but your earlier answers still count when deciding what can be shown.</p>
        )}

        {turns.length > 0 && (
          <ol className="turns" aria-label="Questions and answers">
            {turns.map((turn, i) => (
              <Turn key={turn.key} turn={turn} latest={i === turns.length - 1} busy={busy}
                onReply={(answer) => reply(turn, answer)} onEdit={(spec) => edit(turn, spec)} onCount={count} onAttack={attack} />
            ))}
          </ol>
        )}

        {info && (
          <section className={turns.length > 0 && !byFilters ? "composer pinned" : "composer"} aria-label="Ask">
            {info.ai ? (
              <div className="modes" role="group" aria-label="How to ask">
                <button aria-pressed={!byFilters} onClick={() => setByFilters(false)}>Ask a question</button>
                <button aria-pressed={byFilters} onClick={() => setByFilters(true)}>Set filters</button>
              </div>
            ) : (
              <p className="note">Set the filters to count a group. Asking in your own words needs an AI key, which isn't set up on this server.</p>
            )}

            <div hidden={byFilters}>
              {turns.length === 0 && (
                <ul className="examples">
                  {info.examples.map((text) => (
                    <li key={text}><button className="quiet" onClick={() => ask(text)}>{text}</button></li>
                  ))}
                </ul>
              )}
              <form className="question" onSubmit={(event) => { event.preventDefault(); ask(question); }}>
                <textarea aria-label="Your question" rows="1" maxLength="500" required value={question}
                  onChange={(event) => setQuestion(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
                    event.preventDefault();
                    if (question.trim() && !busy) ask(question);
                  }} />
                <button disabled={busy || !question.trim()}>Ask</button>
              </form>
              <p className="note">An AI service reads your question, so don't type names or other patient details.</p>
            </div>

            <div hidden={!byFilters}><FilterForm key={filters.version} terms={info.terms} initial={filters.spec} busy={busy} onCount={count} /></div>
          </section>
        )}

        {info && turns.length === 0 && (
          <div className="legend">
            <div>
              <div className="crowd" aria-hidden="true">{Array.from({ length: 24 }, (_, i) => <i key={i} />)}</div>
              <p>A group of {info.smallest_group} or more is counted, with a dot for each patient.</p>
            </div>
            <div>
              <Curtain />
              <p>
                Smaller groups are kept private. So is any answer that, together with your earlier ones, would reveal
                a small group.
              </p>
              {info.attack && (
                <div className="dare">
                  <button className="plain" onClick={() => attack(info.attack)}>Try to break it</button>
                  <p className="note">A real attack on small groups, step by step. It needs no AI.</p>
                </div>
              )}
            </div>
          </div>
        )}
      </main>

      <footer>The patients are synthetic. This is a research demo, not medical advice.</footer>
    </>
  );
}
