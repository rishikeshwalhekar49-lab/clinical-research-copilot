# Clinical Research Copilot

Ask a clinical question in plain English and get counts, percentages and differences. AI agents plan the counts and write
the filters. A Privacy Guardian refuses every answer that would reveal a small group, even across several questions.

**Try it: [clinical-research-copilot.onrender.com](https://clinical-research-copilot.onrender.com)**. The site sleeps when
nobody uses it, so the first page can take a minute.

![The app counts 26 patients who took tamoxifen, then keeps "And only women?" private, because the two answers together could single someone out.](docs/kept-private.jpg)

The 3,539 patients are synthetic. This is a research demo, not medical advice. Built for the
[Zyrelyx Global AI Hackathon](https://zyrelyx-global-ai-hackathon.devpost.com).

## The problem

Tools that share patient counts usually hide small groups. That is not enough. Say 40 patients took a drug and 37 of them
are women. Both numbers look harmless, but together they say that exactly 3 men took it. This app remembers what each
visitor was told, and refuses the answer that would complete such a puzzle.

## How it works

```mermaid
flowchart TB
    subgraph read["1. Understand the question"]
        direction LR
        question["Question in<br/>plain English"] --> planner["Planner (AI)<br/>splits it into<br/>counts"]
        planner --> lookup["Term lookup<br/>finds the<br/>medical codes"]
        lookup --> query["Query agent (AI)<br/>writes filters,<br/>never SQL"]
        query --> confirm["You confirm<br/>the group"]
    end
    subgraph decide["2. Protect, then count"]
        direction LR
        store[("Patient store<br/>and what you<br/>were told before")] --> rules["Guardian rules<br/>group size and<br/>earlier answers"]
        rules --> guardian["Guardian AI<br/>can only<br/>object"]
        guardian --> service["Query service<br/>checks the rules<br/>again, counts"]
    end
    read --> decide
    decide -->|all agree| answer["Counts of 10 or more,<br/>and their percentages"]
    decide -->|any of them refuses| hidden["Kept private,<br/>with the reason"]

    classDef ai fill:#f6d9e1,stroke:#a3284e,color:#1b2530
    classDef code fill:#dbe8ee,stroke:#3b6a85,color:#1b2530
    class planner,query,guardian ai
    class lookup,rules,service code
```

Pink steps are AI, blue steps are plain code. [LangGraph](https://github.com/langchain-ai/langgraph) runs the flow and
pauses it until you confirm. Code
works out the percentages and differences, and writes the report you can download ([an example](docs/example-report.md)). The page shows every step live: what it received and returned, the time and the tokens.

| Step | What the AI is sent | What it may return |
|---|---|---|
| Planner | The question, and up to 3 earlier groups of this chat, in words | Which counts are needed, and the terms they use |
| Query agent | The question, and the terms that were found in the data | Filters as JSON: condition, drug, age, gender, lab result |
| Guardian AI | The question, the group, and up to 15 earlier groups of this visitor, in words | "No concern", or an objection |

Every AI answer has to fit a strict [Pydantic](https://docs.pydantic.dev) model and pass checks in code. If it doesn't, the
AI is asked again, then a second model. If the AI service is down, a word matcher reads the question instead, the example
questions use filters that the AI wrote for them earlier, and the filter form works without any AI.

**Try to break it:** this button on the start page runs two real attacks step by step, without AI
([`copilot/examples.py`](copilot/examples.py)). In the second one, no two answers give anything away, but all three would.

## What protects the patients

1. **The AI never sees a patient, a count or a refusal.** It gets the question, medical terms and descriptions of groups.
2. **The AI never writes SQL.** It fills in a fixed set of filters, which are checked twice and sent to the database as
   values, never as code.
3. **Fixed rules decide.** The Guardian AI can stop a question that the rules allowed. It has no way to allow one that they
   refused.
4. **Groups under 10 are never shown**, and neither is 0. Conditions, drugs and labs that fewer than 10 patients have
   can't be searched for.
5. **Answers are checked together.** A new answer is refused if it is within 10 patients of an earlier one, or if adding
   and subtracting any of your answers would give the size of a group under 10
   ([`copilot/audit.py`](copilot/audit.py)). The total number of patients counts as an answer that everybody has.
6. **The history belongs to the visitor, not the chat.** A new chat or a restart does not reset it. If it can't be saved,
   there is no answer.
7. **Percentages and differences follow the same rules.** A percentage also tells how many patients are left over, so it is
   shown only if that rest is 10 or more and passes the same check. Differences under 10 are not shown
   ([`copilot/compare.py`](copilot/compare.py)).

### What it does not protect against

- **There is no sign-in.** Visitors are recognised by a signed cookie. Someone who clears it, or several people who pool
  their answers, can still work out a small group. Real patient data would need real accounts.
- The check covers adding and subtracting. It does not cover outside knowledge or estimates such as "at least" and
  "at most".
- The question itself goes to an AI service (Groq), so nobody should type a patient's name. The page says so.
- The AI can misread a question. That is why you confirm the group first. Code also lists words it seems to have dropped,
  but it can't catch all of them.
- The Guardian AI can miss a disguised question about one person. The fixed rules still apply to it.

[`DESIGN.md`](DESIGN.md) has every design decision and the full list of limits.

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
- Percentages, differences and the report came later, so this table does not cover them. We tried ten extra questions with
  the real AI. At first, one percentage was of the wrong group, one compared the wrong groups and one was missing. Code now
  checks the starting group. After that all ten were right, and every group in them had the same size in the raw files.

## Run it on your computer

You need Python 3.10 or newer (tested with 3.11) and Node 22.12 or newer.

```bash
git clone https://github.com/rishikeshwalhekar49-lab/clinical-research-copilot.git
cd clinical-research-copilot
python3 -m venv .venv && source .venv/bin/activate
pip install .
```

Download the four data files (341 MB) and build the patient store:

```bash
mkdir -p coherent-clinical-data-csv
for f in patients conditions medications observations; do
  curl -o coherent-clinical-data-csv/$f.csv https://synthea-open-data.s3.amazonaws.com/coherent/unzipped/csv/$f.csv
done
python -m cdp run --data coherent-clinical-data-csv --out output   # cleans the data, under a minute
python -m copilot.serving                                          # the small store the website uses
```

Build the page and start the website on http://localhost:8000:

```bash
cd web && npm ci && npm run build && cd ..
python -m copilot.server
```

The filter form works right away. For questions in your own words, copy `.env.example` to `.env` and add a free
[Groq key](https://console.groq.com/keys). The daily limits per visitor can be changed there too.

### Tests

```bash
python -m unittest discover -s tests     # 212 tests, made-up data and a fake AI, a few seconds
npm --prefix web test                    # 5 tests of the report
```

15 of them need a real Postgres and are skipped without one. Name an empty test database (its tables are deleted):
`TEST_DATABASE_URL=postgresql://...`

To repeat the evaluation with the real AI (about 6 minutes, and about 40 of the 100 free AI requests a day per model):

```bash
python -m eval.run_eval --data coherent-clinical-data-csv
```

## Put it online

The live site runs on Render's free plan. Render wipes the disk of a free website at every restart, so the patient store
and the privacy history are kept in a free Postgres database next to it ([`copilot/online.py`](copilot/online.py)).

1. Copy this repo to your own GitHub account. Data, keys and databases are git-ignored and stay on your computer.
2. In Render, choose New, Blueprint, and pick the repo. [`render.yaml`](render.yaml) sets up the website and the database.
   Render asks for `GROQ_API_KEY` and creates the other secrets itself.
3. The first start stops with "the database holds no patient store yet". Upload the store from your computer:
   - in Render, open `copilot-db`. Under PostgreSQL Inbound IP Rules, add your own IP address
   - copy the External Database URL, run `python -m copilot.online` and paste it (it stays hidden)
   - remove your IP address again, so that only the website can reach the database
4. Open the website in Render and choose Manual Deploy.

Good to know:
- After 15 minutes without visitors the site goes to sleep. The next visitor waits about a minute.
- **Render's free database stops working 30 days after it was created**, and the site with it.
- If the database can't be reached, nothing is counted and the page says why.
- `requirements.lock` pins the exact package versions that were tested. After changing `pyproject.toml`, run the command
  at the top of that file with `-o requirements.lock`.

## The data pipeline (`cdp`)

Turns the four raw CSV files into one clean store: real dates, one unit per lab, generic drug names, made-up patient IDs
and shifted dates. It needs only Python's standard library and works on any folder with the same four files and columns.

It was built around one research question: how many adults with diabetes who started metformin later had an HbA1c above
5.7%? **The answer is 66 patients**, with and without date shifting, and a separate counter on the raw files gets 66 too.

| Output | What it is | Who may see it |
|---|---|---|
| `output/clinical.db` | The clean store | Researchers, through the query service |
| `output/audit.db` | Every rejected or removed row: file, line, rule, reason | Data steward only (reasons quote raw values) |
| `output/pipeline_report.md` | Rows in and out, rows per rule, drug names | Anyone |

```bash
python -m cdp ask                                                # the research question
python -m cdp count --condition 44054006 --drug metformin        # any other group
python -m cdp demo --data coherent-clinical-data-csv             # planted bad rows and attacks, see demo_output.txt
```

The key for the made-up IDs is read from `$CDP_SECRET`, or `~/.cdp/secret.key`, which is created on the first run. The same
key gives the same IDs every time. **Never commit it.**

<details>
<summary>What each file does</summary>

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
copilot/examples.py     the example questions, and the attack behind "Try to break it"
copilot/describe.py     a filter spec in words, and what a question asked that it leaves out
copilot/compare.py      percentages and differences between the groups of one question
copilot/guardian.py     the Privacy Guardian: rules, then an AI that can only object; safer alternatives
copilot/flow.py         the LangGraph flow: plan, look up terms, write filters, confirm, review, count, compare
copilot/serving.py      builds the small store the website uses, without anything counting does not need
copilot/api.py          the web API: live steps as server-sent events, and the signed user cookie
copilot/online.py       keeps the store and the history in Postgres when the server's own disk does not last
copilot/server.py       starts the website
render.yaml             start-up settings for Render

eval/questions.json     20 questions and the groups they mean
eval/attacks.json       10 attacks on the privacy rules, half of them in several steps
eval/raw.py             counts patients straight from the raw CSV files, to check the app against
eval/run_eval.py        asks the real app and writes eval/results.md and the table above

web/                    the page (Vite + React): the chat, the live steps, the filter form, the privacy history and the report
```

</details>

## Credits

**Team.** Base pipeline (`cdp`) built by our team, including Clayton Dcunha, in December 2026. The app around it
(`copilot`, `web`, `eval`) was built for this hackathon.

**AI help.** The code, tests and texts were written with an AI assistant, Claude Code by Anthropic. What the AI got wrong and
how we noticed is in the AI log in [`DESIGN.md`](DESIGN.md#ai-log).

**Data.** [Synthea Coherent Data Set](https://registry.opendata.aws/synthea-coherent-data/), MITRE,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Cleaned and changed as described above, and not included in this
repo. Walonoski J, et al. The "Coherent Data Set": Combining Patient Data and Imaging in a Comprehensive, Synthetic Health
Record. *Electronics* 2022, 11(8), 1199. [doi:10.3390/electronics11081199](https://doi.org/10.3390/electronics11081199)

**AI models**, through [Groq](https://groq.com): `openai/gpt-oss-20b`, `openai/gpt-oss-120b` and `qwen/qwen3.8-27b`.

**Hosting.** [Render](https://render.com) for the website and the Postgres database.

**Libraries**

| Library | Used for | Licence |
|---|---|---|
| [LangGraph](https://github.com/langchain-ai/langgraph) | Running the agents, and pausing until you confirm | MIT |
| [Pydantic](https://github.com/pydantic/pydantic) | Checking every AI answer | MIT |
| [OpenAI Python library](https://github.com/openai/openai-python) | Talking to Groq | Apache 2.0 |
| [FastAPI](https://github.com/fastapi/fastapi) and [Uvicorn](https://github.com/Kludex/uvicorn) | The web server | MIT, BSD 3-Clause |
| [Psycopg](https://github.com/psycopg/psycopg) | Talking to Postgres | LGPL 3.0 |
| [React](https://github.com/facebook/react) | The page | MIT |
| [Vite](https://github.com/vitejs/vite) and [its React plugin](https://github.com/vitejs/vite-plugin-react) | Building the page | MIT |

The packages these bring along are listed in [`requirements.lock`](requirements.lock) and
[`web/package-lock.json`](web/package-lock.json).
