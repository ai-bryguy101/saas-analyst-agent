# Feature Specification: Swappable agent harness

**Feature branch**: `claude/project-thread-ofnqev`
**Created**: 2026-12-01
**Status**: Draft for Bryan's review. Two open choices in section 5.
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
2. A "perfect" stand-in setup that returns the answer key scores 52 of 52.
   Together they prove the scorecard can tell bad from perfect.

### User story 6: See what a framework would have done (P3)
For each slot, a short note says how LangChain, LlamaIndex or LangGraph would
do the same job and what that saves and costs. Where it is cheap, the
framework's version is a plug-in that can be scored like any other part.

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
  local models later without changes to the frame (open choice O1).
- **HR-005** These stay fixed in the frame, never swappable, so a comparison
  is fair and safety never depends on a swapped part: the citation checker,
  the SQL guard, the spend meter and caps, the trace logger and the exam
  grader.
- **HR-006** Every run records the setup file, the code version, model IDs,
  prices used, every answer and every step, under `results/`.
- **HR-007** The exam grader is the same for every setup (open choice O2).
- **HR-008** Each slot has a framework note in `docs/frameworks/`.
- **HR-009** Paid runs show an estimated cost first and need a budget flag.

## 4. Metrics

| Metric | How it is measured |
|---|---|
| Right answers | Golden facts answered correctly, tuning and held-out split apart |
| Right sources | Share of answers whose citations land on a passage in the fact's trail |
| Cost per question | Tokens used × the price table pinned in the run record |
| Speed | Seconds to first word and to the full answer (median and slowest 5%) |
| Real-use rating | Thumbs-up share of logged real questions, per setup |

## 5. Open choices [NEEDS CLARIFICATION]

| ID | Choice | Options | My pick |
|---|---|---|---|
| O1 | How the answering-model slot talks to models | (a) OpenAI-compatible format for every model; (b) one interface of our own with two adapters: the native Claude API and the OpenAI-compatible format (Ollama and others) | (b): Claude's OpenAI-compatible layer drops prompt caching and is described by Anthropic as for testing, not production |
| O2 | Who grades "why" answers on the exam | (a) Code checks only; (b) code checks for numbers, IDs and dates, plus one pinned Claude model with a rubric for written answers | (b) with Sonnet 5.5 pinned as grader, never the model being tested |

## 6. Success criteria

- **HC-001** Empty stand-in setup: full exam at $0; perfect stand-in: 52 of 52.
- **HC-002** Swapping any one slot is a one-line change in a setup file.
- **HC-003** Setup #1 (the D1 to D9 picks) runs the exam end to end.
- **HC-004** `harness compare` shows at least two setups side by side with all
  four metrics.
- **HC-005** Every slot has its framework note.
