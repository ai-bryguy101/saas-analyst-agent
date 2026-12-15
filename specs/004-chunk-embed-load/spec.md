# Feature Specification: Chunk, embed and load into Postgres (ingest step 2)

**Feature branch**: `claude/project-thread-edb1mh`
**Created**: 2026-12-14
**Status**: Built and checked with the stand-in embedder and the stand-in
model. The real voyage-4 run waits for Bryan's key on his Mac.
**Input**: Bryan, Dec 14: "Go with your picks", in answer to: add the chunk
router, and use BM25 as the main keyword search with built-in ranking kept as
an option. Decisions are in ADR-0020 and ADR-0021.
Bryan, Dec 14: "Add both to step 2", in answer to: (1) read log files into
SQL rows with daily summary cards, and (2) let the agent's SQL reach the new
tables. Decisions are in ADR-0022 and ADR-0023 (user stories 6 to 8).

Step 1 (spec 003) turned raw files into labeled blocks and table rows in a
SQLite parse store. Step 2 makes them searchable in Postgres.

## 1. User scenarios and testing

### User story 1: One command loads the corpus (P1)
Bryan runs `./harness ingest SETUP`. Blocks become passages with vectors and
two keyword indexes; table rows become SQL tables.

**Acceptance**
1. Ingest reads the parse store. It never parses again.
2. Every parsed block with text is in at least one passage (coverage check).
3. Every parsed table row is in Postgres, with `source_file` and `source_line`.
4. A stopped run starts again after the last loaded file.
5. `--estimate` prints passage counts and the embedding cost with no database.

### User story 2: The right chunker for each shape (P1)
**Acceptance**
1. The chunk router sends each block to a chunker by its kind and fields
   (ADR-0020): email to `message`, chat and logs to `time_window`, call turns
   to `turn`, documents to `section`, pages to `page`, records to
   `record_card`, anything else to `fallback_window`.
2. No passage passes `max_tokens` (500 by default) except by the short title
   line put on top.
3. A passage cut from a long block keeps a locator that points at its lines.
4. The rules are setup data: a setup can name a rule set or give its own.

### User story 3: Evidence still findable (P1)
**Acceptance**
1. Each evidence string of the 52-fact exam is in one passage or one SQL row
   of its file. A string cut by a chunk edge is reported as `split`.
2. The result matches step 1: 51 of 52, with GF20 flagged as an image
   misread (stand-in vision).

### User story 4: Both keyword searches, swappable (P1)
**Acceptance**
1. Retriever parts `bm25`, `fulltext` and `hybrid` run on the same index.
2. If pg_search is missing, ingest stops with a clear message.
3. A search probe reports the top-10 hit rate and speed of each keyword
   search on the evidence strings.

### User story 5: Real embeddings on his Mac (P2)
**Acceptance**
1. The `voyage` embedder reads `VOYAGE_API_KEY` from the environment or the
   git-ignored `.env`. The key is never logged.
2. Batches stay inside Voyage's limits; 429 and 5xx answers are retried.
3. `cap_tokens` stops the run before it passes the cap.

### User story 6: Log files are SQL rows (P1, ADR-0022)
**Acceptance**
1. Web access logs, application logs (log4j style) and firewall syslog are
   read into one table per file, with typed columns (time, integer, number)
   and the source line of every row. A stack trace joins the row above it.
2. A line that fits no pattern stays as a text block, tagged `unmatched`,
   and is counted in the parse coverage report.
3. Each log file also gets one summary card per day (count, levels or
   status codes, top paths or messages, busiest hour). The cards are
   passages; the raw lines are not embedded.
4. One view per family stacks its files: `log_web_access`, `log_app_log`,
   `log_syslog`. The `message` column has a keyword (GIN) index.
5. Ingest stops with a clear message when the parse store is newer than the
   index (`--fresh` loads again).

### User story 7: The agent's SQL reaches the loaded tables (P1, ADR-0023)
**Acceptance**
1. A setup with `sql: {tables: analytics}` lets `run_sql` read every loaded
   table and view, and nothing else (guard allowlist from the database).
2. The SQL runs as `analyst_reader`, a role with SELECT on the analytics
   schema only, in a read-only transaction with a time limit. It cannot read
   `tables_index` or any other schema, even if the guard missed a query.
3. Files split by month or year with the same columns become one view each
   (`split_*`), so one query covers all of them.
4. `describe_schema` shows only the tables that a table finder picks for the
   question (BM25 on the table cards plus vectors, merged by rank), not all
   of them. With `profiler: true` it shows profiler notes for those tables.
5. Old setups keep their setup IDs.

### User story 8: A SQL exam on the real tables, written by code (P1, ADR-0023)
**Acceptance**
1. `./harness sql-exam make-real SETUP` writes questions from the database
   by fixed templates and a fixed seed, and freezes the correct rows. No
   question is written by hand; questions name files, never tables.
2. `./harness sql-exam check-real SETUP` proves every gold query still gives
   the frozen rows and measures how often the finder puts the right table
   in its top 1, 3, 6 and 10.
3. The exam questions and answers never go into a prompt, example or note.

## 2. Out of scope
- The test grid (chunk size 200/400/800 x search depth 4/8/16). Defaults stay.
- An ID crosswalk or hand-made views (proposed on Dec 10, not decided).
- The website, the server, the real model run.

## 3. Results (Dec 14, stand-in embedder, cloud test box)
First build (before user stories 6 to 8) in brackets.

| Measure | Value |
|---|---|
| Files | 8,308 parsed (1 skipped) |
| Blocks covered | 60,737 of 60,737 [77,293] |
| Passages | 49,816 [114,901]: record_card 32,085, time_window 12,944 [78,444], message 2,614, section 1,301, page 640, turn 232 |
| Passage tokens | about 2.65M [about 28M] |
| Log rows | web access 1,578,362, app log 61,313, syslog 56,895; 416 daily cards; 0 lines unmatched |
| Tables | 980 tables [961], 4,939,721 rows [3,243,151], 0 values that did not fit their type |
| Views | 3 family views, 45 split-file views over 806 tables; 203 table cards for the finder |
| Agent SQL | allowlist of 1,028 tables and views; `analyst_reader` refused on `tables_index` and the `sqlexam` schema |
| Evidence | 51/52 facts; 171 strings in one passage, 141 in a SQL row, 0 split, 1 misread (GF20), 0 missing |
| Search probe (top 10) | BM25 168/171 (misses GF07, GF26, GF51), median ~2 ms; built-in 118/171, median ~17 ms |
| Real-table SQL exam | 21 questions from 12 tables; gold 21/21; finder recall @1 71%, @3 95%, @6 100%; stand-in model 21/21 with and without the profiler |
| Prompt size (SQL exam) | median 956, max 1,198 tokens; with profiler median 1,205, max 1,662 (4K budget) |
| 52-fact exam | 50/52 on pg-standin-hybrid after merging main (answer key fix and Bryan's grades), 2 waiting for his mark |
| Time | passages about 30 s with the stand-in embedder; tables about 2 min after a re-parse |
| Size | whole database 1.5 GB: tables schema 1,174 MB, passages 243 MB (256-dim stand-in vectors) |
| Size with voyage-4 (estimate) | under 2 GB in all (not measured) |
| Embed tokens (estimate) | about 3.5M; free inside the 200M free tokens, else about $0.21 |
