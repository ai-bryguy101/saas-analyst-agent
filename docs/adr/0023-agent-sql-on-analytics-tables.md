# ADR-0023: The agent's SQL reaches the loaded tables, read-only, through a table finder

- Status: Accepted
- Date: 2026-12-14
- Decider: Bryan

## Context
Step 2 loaded 980 tables (4.9M rows) into Postgres, but `run_sql` could only
read the 10 SQL exam tables (ADR-0016). The model cannot see 980 table
descriptions in a 4K context (ADR-0015), and a SQL guard alone is one lock:
if it misses a query, nothing else stops it.

> Bryan, 2026-12-14: "Add both to step 2" (point 2: SqlGuard allowlist,
> read-only database user, table finder, profiler on the new tables, and a
> real-table SQL exam)

## Options considered
1. **Show every table.** Simple; about 60K tokens of schema. Does not fit.
2. **Hand-made views and notes for the important tables.** Good for the model,
   but they fit this company's data only (Bryan's Dec 10 rule: help the model
   in general, not for our exact case).
3. **Find the tables per question, read through a locked role.** Built from
   the database by code, so it works for any data.

## Decision
Option 3, as a setup switch: `sql: {tables: analytics, find_tables: 6}`.
Setups without it keep the SQL exam tables and their setup IDs.

1. **Two locks.** The guard allows SELECT on the loaded tables and views only
   (allowlist read from the database). The query then runs as
   `analyst_reader`: a role with no login, SELECT on the analytics schema only,
   no access to `tables_index`, in a READ ONLY transaction with a 5 s limit.
2. **Quoted names.** The guard now reads `"tables_index"` and `"pg_sleep"(5)`
   like plain names, so quotes cannot hide a table or a function.
3. **Split-file views.** Tables whose paths differ only in digits and whose
   columns and types are the same become one `split_*` view (45 views over
   806 tables). One query covers every month; the finder sees one card.
4. **Table cards and finder.** One card per table or view (name, files, rows,
   columns with types, one sample row): 203 cards. The finder ranks them by
   BM25 on the card words and by vectors from the setup's embedder, merged by
   rank (RRF, k = 60). `describe_schema(topic)` shows the top 6.
5. **Profiler on demand.** With `profiler: true`, `describe_schema` shows the
   profiler notes (ADR-0017) of the chosen tables instead. Each table is
   profiled once and cached; a big view is sampled.
6. **A real-table SQL exam written by code.** `sql-exam make-real` picks
   tables and columns with fixed templates (counts, distinct counts, top value,
   maximum, per month) and a fixed seed, names files and never tables, and
   freezes the correct rows. It is kept out of every prompt and example.

## Consequences
- Finder: the right table was in the top 1 for 71% of the 21 real questions,
  top 3 for 95%, top 6 for 100% (stand-in embedder; voyage-4 should do better).
- Prompt size stays inside 4K: median 956 tokens, 1,205 with the profiler.
- The stand-in model scores 21/21 both ways; this proves the plumbing, not a
  model. A real model adapter is next.
- Watch: `describe_schema` now takes a `topic`, which changes the tool's
  wording for every setup, including the SQL exam ones.
- Watch: a file whose columns drifted over time stays out of its split view.
- Watch: the generated exam depends on the database; when the tables change,
  `check-real` says so and `make-real` writes a new version.
