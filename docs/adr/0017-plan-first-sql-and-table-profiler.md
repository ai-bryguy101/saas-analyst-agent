# ADR-0017: Plan-first SQL (always on) and an automatic table profiler (switch)

- Status: Accepted (the two asks); the details marked "my pick" wait on Bryan
- Date: 2026-12-10
- Decider: Bryan

## Context
Bryan wants the model helped with SQL, but fairly:

> Bryan, 2026-12-10: help the model "not in a way that cheats like for our
> exact scenario... just in general for any situation and any information"

The test we use: a helper is fair if code builds it from whatever database it
is given, or it comes from public data. It is cheating if we hand-write it
with the answer key in mind. So the "clean views" idea was dropped.

Llama 3.1 8B writes one token at a time, left to right, and is not a
reasoning model. If it starts with SELECT, it picks columns before it has
decided which tables to join or what one result row means.

> Bryan, 2026-12-10: "Definitely add the reasoning then let's have a switch to
> turn off and on the Automatic table profiler for testing"

## Decision
### Plan first (always on)
- Before any SQL the model writes a plan: Tables, Join (which column equals
  which), One row (what one result row means), Filters. Then the SQL.
- The SQL exam prompt asks for it (prompt version `sql_exam_v2_plan_first`),
  and the agent's `run_sql` tool takes a required `plan` argument.
- Code checks the plan (my pick: warn, never block): does every table it
  names exist, and does the SQL use a table the plan did not name? Warnings
  are saved beside the query, so a person sees them, and a retry helper could
  use them later.

### Automatic table profiler (a switch)
- In the setup file: `sql: {profiler: true}`. Off by default. The switch is
  part of the setup ID, so profiler on and off are two setups in the log.
  Setups that leave it off keep the ID they had before.
- `backend/harness/sql_profiler.py` reads any Postgres schema: columns and
  types from the catalog; filled share, distinct count, min and max; the top
  5 values of columns with 20 or fewer values; the common shape of text
  values (999999, 99/99/9999); ID tags; likely joins, found by testing 1,000
  values of each ID column against every other ID column, also after removing
  leading zeros. Tables over 200,000 rows are read through a repeatable sample.
- It writes one note per table and caches them per database version.
- With the switch on (my pick), the notes replace the plain schema text in
  the prompt. `profile_tables: k` sends only the k tables closest to the
  question, chosen by the setup's embedder; the default 0 sends all.
- On the exam tables it found the BRIX number join (75% match only after
  removing leading zeros), the DD/MM/YYYY and CYYMMDD text dates, and the
  ticket-to-organization join, with no hand-written hints.

## Consequences
- Plan first costs about 100 to 150 output tokens per query, close to $0 on
  Llama, and a little time.
- All 10 notes take about 1,900 tokens, against about 1,300 for the plain
  schema with sample rows. That fits the 4K budget (ADR-0015) here. A large
  database will need `profile_tables` set to 3 or 4.
- The stand-ins cannot show whether the profiler helps; the perfect stand-in
  scores 20/20 either way. The real test is Llama with the switch on and off.
- Not built yet, and not decided: peek queries, database error feedback with
  retry, write-3-and-vote, and a public held-out test such as BIRD.
