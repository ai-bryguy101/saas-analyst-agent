# ADR-0012: A swappable agent harness with 10 slots and fixed rails

- Status: Accepted (O1, O2 and run-logger choices L1 to L3 decided Dec 1)
- Date: 2026-12-01
- Decider: Bryan

## Context
> Bryan, 2026-12-01: "I want to build out the AI Agent harness that is modular so we can swap out things like tokenization model, tools, databases, etc I want to make the frame of the Agent that we can plug different parts into and see how they perform."

Bryan answered a set of questions one at a time and confirmed the write-up
with "Sounds right". His answers: 10 swappable slots; one YAML file and one
command per setup, a web page with dropdowns later; run one setup for a while,
then change parts and compare, no grid search; a fixed exam plus a real-use log
with his thumbs up or down; metrics of right answers, right sources, cost and
speed; results in the terminal and in repo files first, a dashboard later;
built from scratch, with notes and plug-ins showing what LangChain, LlamaIndex
or LangGraph would have done ("both I want to do it from scratch but I want to
see what parts the frameworks would have made easier how they work and how I
could have used them to see the trade-offs"); cloud models now, local later
("Cloud now, local-ready").

## Options considered
1. **One fixed pipeline** (the 001 plan as written): least code, but every
   experiment means editing code, and results are hard to compare.
2. **Adopt a framework** (LangChain, LlamaIndex or LangGraph) as the frame:
   swappable parts for free, but the frame itself becomes a black box, which
   is the part Bryan wants to understand and show.
3. **Our own frame with slots and a registry**, framework parts allowed as
   plug-ins: more code up front, every seam visible and explainable.

## Decision
Option 3. The slots are: answering model, embedding model, chunking
tokenizer, chunker, retriever, reranker, data store, tools, prompts, agent
loop. The citation checker, SQL guard, spend meter, trace logger and exam
grader are fixed rails outside the slots, so safety never depends on a
swapped part and every comparison uses the same ruler.

## Consequences
- Every experiment is a setup file and a scorecard row, which is the
  portfolio story: "here is what each choice did to accuracy and cost".
- Swapping an ingest-side part (tokenizer, chunker, embedder, store) needs a
  new index; indexes are cached by a fingerprint of those parts.
- More code before the first real answer. ADR-0013 orders the work so the
  frame is proven with stand-ins first.
- Supersedes nothing; D1 to D9 (ADR-0004 to ADR-0011) become the parts of
  setup #1.

## Decisions on the open choices (2026-12-01)
> Bryan, 2026-12-01, on O1 and O2: "1. My pick: B. Same "local-ready" result, and the cloud setup keeps its cheaper cached calls. 2. Code checks plus a human grader"

- **O1, model socket: (b).** One interface of our own (`AnsweringModel` in
  `backend/harness/slots.py`, messages in our own format) with two adapters:
  the native Claude API, which keeps prompt caching, and the
  OpenAI-compatible format for Ollama and other local or cloud models.
- **O2, exam grader: code checks plus Bryan.** Bryan changed my pick (a
  pinned Sonnet grader). Code checks score exact values (numbers, IDs, dates,
  names). Answers with no exact values, and "why" answers, wait in a queue
  that Bryan marks right or wrong with `harness grade`. A mark is stored
  against the exact words of the answer, so an identical answer in a later
  run keeps his mark. No model grades another model, so the ruler costs $0
  and cannot drift.

## Addition: run logger (2026-12-01)
> Bryan, 2026-12-01: "I also want to add something to the agent harness. A logger so after every completed run a write is done to a database that contains the most important AI agent metrics for every question it answers with a setup ID every unique setup created/used needs an ID"

Every completed run writes one row per answered question to a database,
with the setup's ID.

> Bryan, 2026-12-01, on L1 to L3: "L1. A L2. C we should always have a key for the hashes L3. I want the metrics and if the answer was satisfactory"

- **L1: one SQLite file**, `results/agent_log.sqlite`. Bryan chose the plain
  file over my pick (a writer that also targets Postgres later). Trade-off:
  nothing to install and one file anyone can open, but it lives beside the
  harness rather than in the app's Postgres. If it ever moves, `harness log
  rebuild` refills a database from the run folders.
- **L2: hash ID plus label, with a key.** The ID is a hash of the parts and
  settings (`s-49e26672`), so the same parts always get the same ID; `S001`
  labels are handed out in order of first use. Bryan added that there must
  always be a key for the hashes: `results/setups/<id>.yaml` per setup (the
  source of truth, so labels never move), mirrored in the `setups` table and
  `results/setup-key.csv`. A hash that would point at two setups stops the
  write.
- **L3: right or not, cost and seconds.** On Dec 1 Bryan dropped the
  question text, answer text and trace path from my pick. On Dec 2 he
  narrowed it further:

  > Bryan, 2026-12-02, on L3: "Make it leaner", then "actually I just want to keep if I say the answer is right and how much it cost in speed and spend"

  A row is `satisfactory` (yes, no or pending, from the code check, his mark
  or his thumb), `cost_usd` and `seconds`, plus the keys a row needs
  (answer ID, setup ID, kind, question ID, time, and a hash of the answer's
  words so his marks find the row). Trade-off: the log answers "which setup is
  right most often, cheapest and fastest" in one query; deeper questions
  (tokens, steps, sources) go to the run folders.
