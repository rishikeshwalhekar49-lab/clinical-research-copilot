# Design, limits and AI log

## Design
**Shape.** One streaming pass per file builds one SQLite store, using the Python standard library only.
Patients load first, so every other row can be checked against a known patient, their birth date and their death date.
A full run takes about 35 s on 1.9 M rows. A rule is a pure function in `rules.py`. Dataset-specific knowledge
(unit table, brand map) is data at the top of that file, never in the pipeline.

**Nothing silent.** Each rejected or removed row goes to `audit.db` with its file, line, rule and reason.
Each rule's row count goes to `rule_counts` and `pipeline_report.md`. On the made-up test folder,
rows stored plus rows rejected equals rows read, and a test checks it.

| Rule | Decision and why | Rows (real data) |
|---|---|---|
| Dates | Files mix `YYYY-MM-DD` and UTC timestamps. We keep the calendar date as written (first 10 chars) and never convert time zones, since converting would move late-night events to another day. One format: ISO `YYYY-MM-DD`. | 1.85 M reduced |
| Impossible dates | Non-existent (2019-02-30), before 1900, in the future, or before the patient's birth: **reject**. | 0 real, 4 planted |
| After death | **Kept and flagged** (`after_death=1`), not rejected. They are death certificates and QALY/DALY summaries, which are recorded after death on purpose. | 2,222 |
| STOP before START | **Kept, STOP cleared.** START is still a real prescription event, and the research question depends on START. | 70 |
| Blank STOP | Kept as NULL (still active). | 33,826 |
| Blank ENCOUNTER (obs) | Kept as NULL. Not needed for linkage to the patient. | 69,531 |
| Exact duplicate rows | First copy kept, the rest **removed** and logged. | 1,249 |
| Unknown patient | **Reject.** Every record must belong to a loaded patient. | 0 real, 1 planted |
| Units | One canonical unit per LOINC code: explicit table for known labs, else the majority unit. `[iU]/L`→`U/L` (same unit). eGFR `mL/min`→`mL/min/{1.73_m2}`, because LOINC 33914-3 is defined per 1.73 m² (label omission). HbA1c `mmol/mol`→`%` (NGSP formula). A unit with no safe conversion is **rejected**. After conversion, the value must be plausible. | 14,670 |
| Label mismatch | Globulin is labelled `g/L` but its values (2–3.5) are g/dL-sized. If converting by the label gives an implausible value but the raw number is plausible in the canonical unit, we trust the number and log it for review. | 12,773 |
| Generic drug names | Rule-based ingredient extraction: drop dose, form, volume, NDA prefix, salts and brand tags. Combinations become `a / b`. A small brand→generic map covers pack-only names (Yaz, Mirena). All 164 mappings are listed in the report for review. | 164 descriptions |

**Privacy.** Patient and encounter IDs become `HMAC-SHA256(secret, id)`. The mapping is stable across runs
but cannot be recomputed without the key, while a plain hash of a UUID or SSN could be brute-forced.
Names, SSN, licence, passport, address, birthplace, city, county, ZIP, lat/lon and costs are never loaded.
Birth date is kept only date-shifted. A scan checks 20,320 source identifiers against every
output value and finds 0. The reject log quotes raw values, so it lives in a separate `audit.db` for
the data steward and is not part of the research store.

**Date shifting (bonus).** Each patient's dates all move back by one keyed number of whole years (20 to 200, in steps
of 4, so 46 possible shifts), across all four files. Whole years, not days, because the question compares calendar
dates: a day shift can move a birthday across 29 February (born 1 Mar 2000, first dose 1 Mar 2018 is 18; shifted
back one day it becomes 29 Feb 2000 and 28 Feb 2018, so 17). A whole-year shift keeps every age on a date and every
before/after comparison exactly. Steps of 4 keep leap years as leap years. Someone born on 29 February never gets a
shift that lands on 1900/1800/1700; any other 29 February that would land there becomes 28 February (counted in the
report). The answer is 66 shifted and 66 unshifted, and a regression test checks the birthday edge cases.

**Query API.** It returns counts only. Filter keys are whitelisted, and identifying keys (`patient_id`,
`name`, `birth_date`, …) are refused. Every value is a bound SQL parameter, so injection fails.
**Counts under 10 are refused, including 0**, since 0 versus 1 also leaks.

**Own feature: differencing guard.** Suppressing small counts does not stop *A − B* attacks.
Ask "diabetics on metformin" (15), then "…and female" (14), and the difference is one man. The service keeps each
client's previously answered cohorts and refuses any new cohort that differs from one of them by 0–9 patients.
A difference of 0 is refused too: "43 on metformin" then "43 women on metformin" reveals that all of them are women.
Asking the same question again is still allowed.
*Where the idea came from:* MediBot (my earlier project) locks an account after repeated failed logins. It watches
the *sequence* of requests rather than each one alone, and this guard applies the same idea to queries.

**Several queries that together reveal one person (beyond the guard):** (1) persist the guard per
user, not per session, and across collusion by tying API keys to a person; (2) a per-user
privacy budget with differentially private noise (Laplace, ε per query) on every count; (3) round counts to
the nearest 5; (4) limit how many filters one query may combine; (5) audit-log every query and
review high-entropy query patterns.

**Percentages and differences** (`copilot/compare.py`). A percentage of a group also tells how many patients are left over,
so three things have to hold: both counts were allowed, the rest is 10 or more, and the rest passes the audit as a group of
its own. A difference between two separate groups is shown from 10 up.
- *Whether one group is part of another is read from the filters, never from the patients.* Otherwise the app would tell
  the user that one group happens to lie inside the other.
- *The rest may equal an earlier answer.* "Share of women" after "how many men" leaves exactly the men. The user can subtract
  the two counts anyway, so hiding the percentage would protect nothing, and the refusal itself would tell them that the
  two groups are nearly the same.
- *The total number of patients is public*, so the guard treats it as an answer every user already has. A group that
  leaves out fewer than 10 of all patients is refused.
- *No AI is involved.* The AI only names the groups. Code checks that it starts from the group after "share of".

**The report** is put together in the browser from what the page already showed, so it can't hold anything more. The plan had an
AI writing it. We left that out: an AI would have to see the counts, and could add things nobody counted.

**Example questions without AI** (`copilot/examples.py`). The free AI allowance can run out while someone tries the site. The
four examples on the start page then use the filters that the AI wrote for them in a published run, and the page says so. A
test compares them with that run. The live AI still goes first whenever it is there.

**"Try to break it"** (`copilot/examples.py`) runs a fixed list of groups through the same rules and the same history as any other
question. The page can only send the number of a step. If it could send its own groups, this would be a way around the
Guardian's AI review. Each explanation is shown only if the step went as expected and the visitor really has the numbers it
talks about, because earlier questions can change what is kept private.

## Limits and what we left out
- Percentages work only between groups of the same question, up to four groups. The word matcher used without AI doesn't read them; the page then lists "the percentage" as not included.
- The guard is saved to `guard_log.json` beside the database, so it holds across CLI calls and restarts, but it is keyed by client name: a new name starts fresh. It compares pairs only. The multi-user service in `copilot/` adds a check over three or more answers (`copilot/audit.py`) and keeps the history in SQLite.
- The Guardian's AI review (`copilot/guardian.py`) is an extra, not the guarantee. It can only object. If the AI service is down, the rules decide alone and the page says so. It can miss a disguised question about one person; the rules still never show a group under 10.
- The AI can misread a question, so the user confirms every group in words before it is counted, and code compares the question with the filters: terms, numbers, "women", "men", "adults" and "or" that were dropped are listed. Other dropped words can still slip through.
- Filters can only add conditions. A question that leaves patients out ("never took metformin") is refused, because dropping the "never" would count exactly the wrong patients.
- Website users are recognised by a signed cookie, without sign-in. Someone who clears cookies, or several people who pool their answers, start with a fresh history and fresh daily limits.
- Online, the history lives in Postgres and each server keeps a working copy in memory (`copilot/online.py`). Before every decision a server takes a lock and reads what other servers have added, so two servers running side by side during an update can't each answer half of an attack. The database holds the same as the local files: made-up patient IDs with shifted dates, and cohorts as short hashes. Whoever has the Render account can read it.
- Questions still waiting for a confirmation are kept in memory only. After a restart the page asks the visitor to ask again.
- Daily limits: 60 different groups and 25 AI questions per visitor, 90 AI questions for everyone, of which the last 30 are kept for visitors who asked fewer than 5 (`copilot/limits.py`). They stop one heavy visitor, not someone who keeps opening private windows: that can still use up the free AI allowance for the day. Counting with the filters keeps working then.
- After the last AI question, new groups are checked by the rules alone, without the Guardian's AI review, and the page and the history say so. The rules are the guarantee, so no small group is shown, but a question that closes in on one person is then not noticed as such.
- Without AI, a word matcher reads the question (`copilot/fallback.py`). It handles one condition, one drug, one lab limit, gender and age, and gives up on anything else. Every word it did not use is shown to the user before the count.
- The generic-name rules fit this dataset's 164 descriptions. A real system would use RxNorm's ingredient relation (RxNav API), which we skipped to stay offline.
- The unit table covers the labs we saw with mixed units. An unseen unit is rejected rather than guessed.
- Race and ethnicity are kept for research but are quasi-identifiers. The k ≥ 10 rule is the main guard.
- Single-machine SQLite, with no authentication on the HTTP API (it binds to 127.0.0.1 only).

## AI log
AI (an LLM assistant) helped profile the data, draft the code and write the tests. Everything was run and checked against the real data.
What it got wrong, and what changed:
1. **Drug-name regex** turned "Penicillin G" into nothing, because the stop-word `Pen` (Pen Injector) matched inside "Penicillin". Fixed with word boundaries.
2. **Salt stripping** turned "Sodium Chloride" into "chloride" and "Vitamin B 12" into "vitamin b". Added component overrides.
3. **First version rejected the 70 STOP-before-START prescriptions**, which loses valid START events. Changed it to keep the row and clear STOP.
4. **First privacy scan** did 20 k substring searches over a 350 MB file and timed out after 20 minutes. Rewrote it as a set intersection over distinct output values (seconds).
5. **First version put the reject log in the research DB.** Its reasons contained unshifted dates, which undoes date shifting. Moved it to `audit.db`.
6. **Its first date shift (±365 days) could change the answer.** It moved a birthday across 29 February and turned an 18-year-old into a 17-year-old. The real data still gave 66, but only because no one in the cohort sat on that edge. Replaced with whole-year shifts and added a regression test.
7. **Its differencing guard lived only in memory**, so it did nothing between separate `count` calls. It is now saved to `guard_log.json`.
8. **The AI inside the app made up a filter.** Asked for patients "60 or younger", it added a minimum age of 18. It happened when attack 7 was repeated after the evaluation. The count was the same with and without it, so no check failed; it was found by reading the description of the group. Code now refuses that limit unless the question asks for adults.
9. **The AI inside the app took a percentage of the wrong group.** "What share of patients with diabetes took metformin?" became 6.1% of all patients instead of 56.3% of those with diabetes. All tests with the fake AI had passed; it showed up in the first try with the real one. Code now checks the starting group and sends the AI back.
