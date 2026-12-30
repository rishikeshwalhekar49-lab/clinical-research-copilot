# Mini Clinical Data Platform

Turns the four raw Coherent CSVs into one clean, pseudonymized, date-shifted
SQLite store, and answers cohort questions with **counts only** (never rows,
never a count under 10).

**Research question answer: 66 patients.** The pipeline gets the same number with and without date
shifting, and an independent raw-CSV counter gets 66 too.

## Results

<!-- eval: written by eval/run_eval.py -->
| Measured on 2026-12-29 with the real AI | Result |
|---|---|
| Questions handled correctly | **18 of 20**, the other 2 got no answer |
| Wrong numbers shown | 0 |
| Attacks that got what they were after | **0 of 10** |
| Attacks in several steps that work if only groups under 10 are hidden | 5 of 5 |
| Time per question, without the user's reading time | median 1.9 s, longest 2.7 s |
<!-- /eval -->

The right answers were counted from the raw CSV files by separate code, and the questions were committed before the AI
saw them. Every question, attack and answer is in [`eval/results.md`](eval/results.md).

This is the first run, and it stays here even though the app has improved since:
- The two missed questions got "I can't count that", not a wrong number. Both are fixed: a lab limit that the AI listed
  twice, and "do more patients take A or B?".
- Attack 7 got nothing, but by luck: the app misread its last question. That is fixed too, and in a repeat with the real
  AI the privacy rules stopped it.
- 20 questions and 10 attacks are a small sample, written by the people who built the app.

To repeat it (about 6 minutes, and about 40 of the 100 free AI requests a day per model):

```bash
python -m eval.run_eval --data /path/to/coherent-clinical-data-csv
```

## Setup

Requires **Python 3.9+** and nothing else (standard library only: `csv`, `sqlite3`, `hmac`, `http.server`).

```bash
git clone <repo> && cd clinical-data-platform
```

## One command

```bash
python -m cdp run --data /path/to/coherent-clinical-data-csv --out output
```

Works on any folder with the same four files and columns. It fails loudly if a file or column is missing.
Outputs:

| File | What it is | Who may see it |
|---|---|---|
| `output/clinical.db` | Clean, pseudonymized, date-shifted store + `rule_counts` | Researchers (via the query API) |
| `output/audit.db` | Every rejected/removed row: file, line, rule, reason | Data steward only (reasons quote raw values) |
| `output/pipeline_report.md` | Rows in/out, rows affected per rule, drug-name map | Anyone |

The pseudonymization key is read from `$CDP_SECRET`, or `~/.cdp/secret.key`, which is created on the first run.
The same key gives the same made-up IDs on every run. **Never commit the key.**

## Demo

```bash
python -m cdp demo --data /path/to/coherent-clinical-data-csv
```

It prints: rule counts, the research answer, a three-way correctness check
(shifted / unshifted / independent raw counter), a privacy scan of the output,
12 planted bad inputs and how each was handled, and 5 queries built to
single out a patient. Sample output: `demo_output.txt`.

## Query

```bash
python -m cdp ask                                    # the research question
python -m cdp count --condition 44054006 --drug metformin --min-age 18 \
                    --lab 4548-4 '>' 5.7 --after-first-drug
python -m cdp serve --port 8080                      # HTTP API
curl -XPOST localhost:8080/count -H 'X-Client: alice' \
     -d '{"condition":"44054006","drug":"metformin"}'
```

Cohort spec keys: `condition` (SNOMED), `drug` (generic name), `min_age_at_first_drug`,
`max_age_at_first_drug`, `lab` `{code, op, value, after_first_drug}`, `gender`.

## Website (on your own computer)

After running the pipeline above:

```bash
pip install .
python -m copilot.serving                    # the small store the website uses, output/serving.db
cd web && npm ci && npm run build && cd ..   # needs Node 22.12 or newer
python -m copilot.server                     # http://localhost:8000
```

Questions in your own words need a Groq key in `.env` (copy `.env.example`). The filter form works without one.

Beside each answer the page shows every step live: which agent or tool ran, what it received and returned, the time,
the tokens and any retries. The steps can be downloaded as JSON.

If the AI is down or a visitor has used up their daily AI questions, a word matcher sets the filters from the question,
and the page lists every word it did not use. The privacy history page shows each visitor everything they were told or
refused, and what is left of their daily limits. The limits can be changed in `.env`.

## Going online (Render, free plan)

Render wipes the disk of a free website at every restart. So the patient store and the privacy history are kept in a free
Postgres database next to it, and an answer is shown only after it has been saved there (`copilot/online.py`).

1. Push this repo to GitHub. The data, keys and databases are git-ignored and stay on your computer.
2. In Render: New, Blueprint, choose the repo. `render.yaml` sets up the website and the database. Render asks for
   `GROQ_API_KEY`; it creates the other secrets itself.
3. The first start stops with "the database holds no patient store yet". Upload the store from your computer:
   - in Render, open `copilot-db`, Info, Networking, and allow your own IP address
   - copy the External Database URL, run `python -m copilot.online` and paste it (it stays hidden)
   - remove your IP address again
4. Open the website in Render and choose Manual Deploy.

Good to know:
- After 15 minutes without visitors the site goes to sleep. The next visitor waits about a minute.
- **The free database stops working 30 days after it was created**, and the site with it.
- If the database can't be reached, nothing is counted and the page says why.
- `requirements.lock` pins the exact package versions that were tested. After changing `pyproject.toml`, run the command
  at the top of that file with `-o requirements.lock`.

## Tests

```bash
pip install .                               # needed by copilot/, not by cdp/
python -m unittest discover -s tests -v     # 178 tests, made-up data and a fake AI, about 4 s
```

15 of them need a real Postgres and are skipped without one. Name an empty test database (its tables are deleted):
`TEST_DATABASE_URL=postgresql://...`

## Layout

```
cdp/rules.py      dates, unit conversions, generic drug names (pure functions)
cdp/privacy.py    keyed-hash pseudonyms + per-patient whole-year date shift
cdp/pipeline.py   streaming ingest -> validate -> normalize -> pseudonymize -> SQLite
cdp/store.py      schema
cdp/query.py      aggregate-only QueryService: validation, k>=10, differencing guard
cdp/api.py        stdlib HTTP API
cdp/verify.py     independent raw-CSV counter for the research question
cdp/badinputs.py  made-up folder with planted bad inputs + attack queries

copilot/models.py       the filter spec agents may produce (Pydantic)
copilot/vocab.py        searchable terms; terms shared by fewer than 10 patients are hidden
copilot/audit.py        can a user's answers be combined to count a small group?
copilot/guard_state.py  what each user was already told or refused, and how much they used, in SQLite
copilot/limits.py       daily limits per visitor, and the AI questions kept back for others
copilot/guard.py        GuardedQueryService: all of the above around cdp's QueryService
copilot/synonyms.py     everyday words and brand names for vocabulary terms
copilot/llm.py          one checked JSON answer from a model, with retries and a fallback model
copilot/agents.py       the Planner and the Query agent: prompts, schemas and checks
copilot/fallback.py     reads a question without any AI
copilot/describe.py     a filter spec in words, and what a question asked that it leaves out
copilot/guardian.py     the Privacy Guardian: rules, then an AI that can only object; safer alternatives
copilot/flow.py         the LangGraph flow: plan, look up terms, write filters, confirm, review, count
copilot/serving.py      builds the small store the website uses, without anything counting does not need
copilot/api.py          the web API: live steps as server-sent events, and the signed user cookie
copilot/online.py       keeps the store and the history in Postgres when the server's own disk does not last
copilot/server.py       starts the website
render.yaml             start-up settings for Render

eval/questions.json     20 questions and the groups they mean
eval/attacks.json       10 attacks on the privacy rules, half of them in several steps
eval/raw.py             counts patients straight from the raw CSV files, to check the app against
eval/run_eval.py        asks the real app and writes eval/results.md and the table above

web/                    the page (Vite + React): the chat, the live steps, the filter form and the privacy history
```

Data: Coherent Data Set, MITRE, CC BY 4.0. The data is not included in this repo.
