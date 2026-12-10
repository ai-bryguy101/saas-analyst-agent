# ADR-0016: A 20-question SQL exam per setup, and the SQL shown beside the answer

- Status: Accepted (the two asks); the details marked "my pick" wait on Bryan
- Date: 2026-12-10
- Decider: Bryan

## Context
Llama 3.1 8B (ADR-0014) writes the SQL behind every number the agent gives.
Small models make quiet SQL mistakes: a plain JOIN that drops a group, a
count without DISTINCT, cents read as dollars. The 52-fact exam (ADR-0011)
checks final answers, so it cannot say whether the SQL step itself is good.

> Bryan, 2026-12-10: "Do this: A SQL exam: about 20 questions, each with a
> known correct result. The harness runs the model's SQL and compares its
> result to the correct result. The score goes in your log for each setup,
> next to the 52-fact exam. Show the SQL: the website shows the query beside
> the answer, so an analyst or an interviewer can check it by eye."

He did not pick the other helpers offered at the same time (clean views,
schema notes, worked examples, retry on error, code sanity checks).

## Options considered
1. **Compare the model's text answer with a number.** Cheap, but a right
   number from wrong SQL passes, and a wrong format fails.
2. **Compare the SQL text with a reference query.** Fails good SQL written
   another way.
3. **Run the model's SQL and compare result rows (execution accuracy).** The
   method the Spider and BIRD text-to-SQL benchmarks use. Chosen.

## Decision
### The exam (Bryan's ask)
- 20 questions in `data/sql_exam/questions.yaml`: 6 easy, 7 medium, 7 hard.
  Each names the traps it tests: ID crosswalk and lost leading zeros, LEFT
  JOIN against JOIN, double counting and duplicate rows, cents against
  dollars, mixed units in one column, dates stored as text (DD/MM/YYYY,
  CYYMMDD), soft deletes, spelling variants, join fan-out.
- Every fact the SQL needs is in the schema, the sample rows or the question.
  The exam tests SQL skill, not company knowledge.
- Three answers are cross-checked against the golden facts (GF12, GF44, GF46).

### How it runs (my picks)
- One model call per question: a fixed exam prompt, the schema text and the
  question. The model writes one SELECT. The setup's own prompt and loop are
  not used, so every setup faces the same test.
- The SQL guard rail checks it. Postgres runs it as `sqlexam_reader`, a role
  that can only SELECT, in a READ ONLY transaction with a 5 s timeout.
- **Fixed exam tables.** `harness sql-exam load` builds 10 "lightly loaded"
  tables in their own schema, `sqlexam`, straight from `data/raw`. All the
  messy quirks stay in. They are separate from the real analytics tables that
  step 1 (parsing) will build, so a score today compares with a score later.
- **Frozen answer key.** `harness sql-exam freeze` runs each reference query
  once and saves the rows in `expected.json`, with the loader version and a
  hash of each reference query. Grading refuses to run if either changed.
- **Comparison rule.** Same row count. Row order ignored unless the question
  asks for an order. Column names and order ignored, extra columns allowed.
  Numbers match within 0.01 or 0.01%. Text must match exactly.

### The log (Bryan's ask)
- Each answer is a run-log row with kind `sql` (yes or no, cost, seconds),
  under the same setup ID as the 52-fact exam. `harness log` prints each
  setup's newest 52-fact score and SQL score side by side.

### Showing the SQL (Bryan's ask)
- Every answer now carries `queries`: for each `run_sql` call, the SQL, the
  plan (ADR-0017), whether it ran, the columns, the first 20 rows, the row
  count, any error and the time. It is saved with every exam answer and every
  `harness ask`, and `harness ask` prints it under the answer.
- The website panel is spec 001 FR-014. The website does not exist yet, so
  the panel waits on it; the data it needs is ready.

## Consequences
- A model's SQL skill is measured on its own, for about 2 cents a run on Llama.
- The stand-ins prove the grader: the perfect stand-in scores 20/20 and the
  empty one 0/20. Real scores wait on the Llama adapter (H020) and Bryan's
  DeepInfra key.
- The exam's tables are not the real ones. If step 1 builds very different
  tables, a second exam on those may be needed.
- The questions must never appear in a prompt or an example library, or the
  score stops meaning anything. A test checks this.
