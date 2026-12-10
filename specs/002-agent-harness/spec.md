# Feature Specification: Swappable agent harness

**Feature branch**: `claude/project-thread-ofnqev`
**Created**: 2026-12-01
**Status**: O1, O2 and L1 to L3 decided (Dec 1); frame and run logger
built with stand-in parts.
**Input**: Bryan, Dec 1: "I want to build out the AI Agent harness that is
modular so we can swap out things like tokenization model, tools, databases,
etc I want to make the frame of the Agent that we can plug different parts into
and see how they perform." He confirmed the write-up of his answers with
"Sounds right" (Dec 1).

This spec comes **before** the build phases of `001-analyst-app`. The analyst
app becomes the first setup that runs inside this frame (ADR-0013).

## 1. User scenarios and testing

### User story 1: Run a setup from one file (P1)
Bryan writes a YAML file that names one part for each of the 10 slots and runs
one command. The agent answers questions using exactly those parts.

**Acceptance**
1. Given a setup file and `harness ask <setup> "question"`, the answer, its
   citations and a trace of every step print in the terminal.
2. Given a setup file that names a part that does not exist, the command stops
   before any model call and lists the parts that do exist for that slot.
3. Changing one line in the setup file changes only that part; the trace shows
   which part ran in each slot.

### User story 2: Score a setup on the fixed exam (P1)
`harness exam <setup>` runs the 52 golden questions and prints a scorecard:
right answers, right sources, cost per question and speed.

**Acceptance**
1. The scorecard reports the 37 tuning facts and the 15 held-out facts
   separately (ADR-0011).
2. A result folder is written to the repo with the setup, every answer, every
   trace and the scores, so any run can be re-read later.
3. Before a run that calls a paid model, the command prints the estimated cost
   and stops unless the run is within the budget given on the command line.

### User story 3: Compare setups side by side (P1)
After changing parts, Bryan compares the new setup against earlier ones.

**Acceptance**
1. `harness compare` prints one row per run with the four metrics and shows
   which slots differ between them.
2. A leaderboard file in the repo is updated after every exam run.

### User story 4: Log real use with a thumbs up or down (P2)
Every real question asked through the harness is logged with its setup, cost,
speed and answer, and Bryan can mark it good or bad.

**Acceptance**
1. `harness ask` ends by asking for a thumbs up or down; skipping is allowed.
2. The comparison shows thumbs-up rate per setup next to the exam score.

### User story 5: Prove the empty frame (P1)
Before any real part exists, the frame runs end to end with stand-in parts.

**Acceptance**
1. An "empty" stand-in setup runs the full exam at $0 and scores near 0.
2. A "perfect" stand-in setup that returns the answer key scores 52 of 52
   once Bryan has marked its written answers (O2).
   Together they prove the scorecard can tell bad from perfect.

### User story 6: See what a framework would have done (P3)
For each slot, a short note says how LangChain, LlamaIndex or LangGraph would
do the same job and what that saves and costs. Where it is cheap, the
framework's version is a plug-in that can be scored like any other part.

### User story 7: Log every answered question to a database (P1)
> Bryan, 2026-12-01: "I also want to add something to the agent harness. A logger so after every completed run a write is done to a database that contains the most important AI agent metrics for every question it answers with a setup ID every unique setup created/used needs an ID"

**Acceptance**
1. After every completed run (an exam run or a `harness ask`), one row per
   answered question is written to the run-log database.
2. Every row carries a setup ID. Every unique setup that is created or used
   gets its own ID, and the same setup always gets the same ID.
3. The database can be rebuilt from the run folders and the real-use log, so
   the files stay the record and the database is the fast way to query it.
4. There is always a key from each setup ID back to the exact parts and
   settings it stands for (Bryan, L2).
5. Each row says whether the answer was right (satisfactory) and what it cost
   in money and seconds; nothing more (Bryan, L3, narrowed Dec 2).

### User story 8: Score a setup's SQL on a 20-question SQL exam (P1)
> Bryan, 2026-12-10: "Do this: A SQL exam: about 20 questions, each with a known correct result. The harness runs the model's SQL and compares its result to the correct result. The score goes in your log for each setup, next to the 52-fact exam."

> Bryan, 2026-12-10: "Definitely add the reasoning then let's have a switch to turn off and on the Automatic table profiler for testing"

**Acceptance**
1. `harness sql-exam run SETUP` asks the model 20 questions with known correct
   results, runs each query read-only and compares result rows (ADR-0016).
2. Each answer is a run-log row (kind `sql`) under the setup's ID, and
   `harness log` shows the SQL score next to the 52-fact exam score.
3. The model writes a plan before its SQL; code checks the plan's tables
   and saves any warning beside the query (ADR-0017).
4. `sql: {profiler: true}` in a setup file turns the automatic table profiler
   on. It changes the setup ID; setups that leave it off keep their old ID.
5. The perfect stand-in scores 20 of 20 and the empty stand-in 0 of 20.
6. No exam question appears in any prompt, profiler or tool text (a test checks).

### Edge cases
- A part that needs a different index (new chunker, tokenizer or embedder) must
  not silently reuse an index built by other parts.
- A model call that fails or times out is recorded as a failed answer, not
  dropped from the score.
- A run stopped half way can be resumed without paying again for answered
  questions.
- The monthly $10 cap (ADR-0005) applies to exam runs too.

## 2. The 10 slots

| # | Slot | What it does | First options |
|---|---|---|---|
| 1 | Answering model | Reads the question, calls tools, writes the answer | Claude Haiku 5.5 (setup #1); later Sonnet 5.5, Opus 5.5, local Ollama models |
| 2 | Embedding model | Turns passages and questions into vectors | voyage-4 (setup #1) |
| 3 | Chunking tokenizer | Counts tokens so the chunker knows where to cut | a standard open tokenizer |
| 4 | Chunker | Cuts documents into passages | follow the document's shape (setup #1); fixed windows |
| 5 | Retriever | Finds candidate passages | hybrid merged by rank (setup #1); keyword only; vector only |
| 6 | Reranker | Reorders candidates | none (setup #1); Voyage reranker later |
| 7 | Data store | Holds passages, vectors and tables | Postgres + pgvector (setup #1); DuckDB after the benchmark |
| 8 | Tools | What the agent may call | search_docs, describe_schema, run_sql, open_doc |
| 9 | Prompts | System prompt, tool descriptions, answer format | prompt pack v1 |
| 10 | Agent loop | How steps are chained | our own tool loop (setup #1); retrieve-then-answer; LangGraph later |

The answering model's own tokenizer comes with the model and is not a slot.

## 3. Requirements

- **HR-001** Each slot has one written interface. Every part implements it, and
  the frame calls parts only through it.
- **HR-002** A setup file names one part per slot plus that part's settings.
  The file is checked against the list of known parts before anything runs.
- **HR-003** Parts that shape the index (tokenizer, chunker, embedder, store)
  produce an index labelled with a fingerprint of those parts. A setup whose
  fingerprint has no index gets one built; a setup whose fingerprint matches
  reuses it.
- **HR-004** The answering-model slot works with cloud models now and accepts
  local models later without changes to the frame (O1: our own interface,
  native Claude adapter plus OpenAI-compatible adapter).
- **HR-005** These stay fixed in the frame, never swappable, so a comparison
  is fair and safety never depends on a swapped part: the citation checker,
  the SQL guard, the spend meter and caps, the trace logger and the exam
  grader.
- **HR-006** Every run records the setup file, the code version, model IDs,
  prices used, every answer and every step, under `results/`.
- **HR-007** The exam grader is the same for every setup (O2): code checks for
  exact values, Bryan's own marks for written and "why" answers.
- **HR-008** Each slot has a framework note in `docs/frameworks/`.
- **HR-009** Paid runs show an estimated cost first and need a budget flag.
- **HR-010** After every completed run, one row per answered question goes to
  the run-log database, with the setup ID (user story 7).
- **HR-011** Every unique setup gets an ID when first created or used; the
  same setup always maps to the same ID, and a key maps each ID back to its
  parts. A hash that would point at two different setups stops the write.

- **HR-012** The SQL exam's answer key is frozen with the loader version and
  a hash of each reference query; grading stops if either changed (US8).
- **HR-013** Every answer keeps the SQL it ran, with the plan, row count, the
  first 20 rows and any error, so a person can check it (spec 001 FR-014).
- **HR-014** SQL helpers given to the model are built by code from the
  database it is given, never hand-written from the answer key (ADR-0017).

## 4. Metrics

| Metric | How it is measured |
|---|---|
| Right answers | Golden facts answered correctly, tuning and held-out split apart |
| Right sources | Share of answers whose citations land on a passage in the fact's trail |
| Cost per question | Tokens used × the price table pinned in the run record |
| Speed | Seconds to first word and to the full answer (median and slowest 5%) |
| Real-use rating | Thumbs-up share of logged real questions, per setup |

## 5. Choices

### Decided
> Bryan, 2026-12-01, on O1 and O2: "1. My pick: B. Same "local-ready" result, and the cloud setup keeps its cheaper cached calls. 2. Code checks plus a human grader"

| ID | Choice | Decision |
|---|---|---|
| O1 | How the answering-model slot talks to models | (b) our own interface with two adapters: native Claude API (keeps prompt caching) and OpenAI-compatible (Ollama and others) |
| O2 | Who grades answers on the exam | Code checks for exact values; Bryan marks written and "why" answers with `harness grade` (he changed my pick of a pinned Sonnet grader) |

How O2 works in code: a fact with exact values is checked by code; a fact with
none goes to Bryan; a "why" question with values needs both. An answer with no
surviving citation is wrong whatever it says (constitution I). Values whose
key marks them as the trap (naive, stale, draft, old, decoy) are optional.

> Bryan, 2026-12-01, on L1 to L3: "L1. A L2. C we should always have a key for the hashes L3. I want the metrics and if the answer was satisfactory"

| ID | Choice | Decision |
|---|---|---|
| L1 | Where the run log lives | (a) one SQLite file, `results/agent_log.sqlite` (he chose this over my pick of a writer that later also targets Postgres) |
| L2 | How a setup ID is made | (c) the hash is the ID (`s-49e26672`), plus a label (`S001`) in order of first use, and always a key from each hash to its setup |
| L3 | What each row holds | Dec 2: only whether the answer was right (satisfactory), cost and seconds, plus the keys a row needs (narrowed from "the metrics plus satisfactory" on Dec 1; my pick was c) |

How L1 to L3 work in code (`backend/harness/runlog.py`):
- **ID.** sha256 of every part with its settings filled in from defaults, plus
  the corpus and run limits; first 8 hex characters. The name, description
  and budget are left out, so a renamed file keeps its ID and a changed
  setting gets a new one.
- **Key.** One file per setup in `results/setups/<id>.yaml` holds the label
  and the exact parts the hash was made from, so labels never move, even on a
  rebuild. The database's `setups` table mirrors it, `results/setup-key.csv`
  shows it on GitHub, and `harness setups` prints it. Every answer row must
  name a setup in the key (foreign key).
- **Satisfactory.** `yes`, `no` or `pending`, from the same verdict as the
  scorecard: the code check, Bryan's mark, or his thumb on an `ask`. An
  answer with no surviving citation is always `no`. A mark he adds later
  updates the row.
- **Row.** Bryan, 2026-12-02, on L3: "Make it leaner", then "actually I just
  want to keep if I say the answer is right and how much it cost in speed and
  spend". Each row is `satisfactory`, `cost_usd` and `seconds`, plus the keys that
  make it work: `answer_id`, `setup_id`, `kind` (exam or ask), `fact_id`
  (GF01 on exam rows), `answered_at`, and `answer_sha`, a hash of the
  answer's words that lets a later mark find its row. Everything else (tokens,
  steps, sources, model, code version) stays in the run folders.

## 6. Success criteria

- **HC-001** Empty stand-in setup: full exam at $0; perfect stand-in: 52 of 52
  once its written answers are marked. Met Dec 1 (tests in `backend/tests`).
- **HC-002** Swapping any one slot is a one-line change in a setup file.
- **HC-003** Setup #1 (the D1 to D9 picks) runs the exam end to end.
- **HC-004** `harness compare` shows at least two setups side by side with all
  four metrics.
- **HC-005** Every slot has its framework note.
- **HC-006** After every exam run and every `ask`, the run-log database has one
  row per answered question with its setup ID.
