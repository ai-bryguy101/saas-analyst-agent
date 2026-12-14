# Feature Specification: Chunk, embed and load into Postgres (ingest step 2)

**Feature branch**: `claude/project-thread-edb1mh`
**Created**: 2026-12-14
**Status**: Built and checked with the stand-in embedder. The real voyage-4
run waits for Bryan's key on his Mac.
**Input**: Bryan, Dec 14: "Go with your picks", in answer to: add the chunk
router, and use BM25 as the main keyword search with built-in ranking kept as
an option. Decisions are in ADR-0020 and ADR-0021.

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

## 2. Out of scope
- The test grid (chunk size 200/400/800 x search depth 4/8/16). Defaults stay.
- The agent's SQL over the new tables (`run_sql` still allows only the SQL
  exam tables). Wiring the guard and profiler to the new schema is next.
- An ID crosswalk or hand-made views (proposed on Dec 10, not decided).
- The website, the server, the real model run.

## 3. Results (Dec 14, stand-in embedder, cloud test box)
| Measure | Value |
|---|---|
| Files | 8,308 parsed (1 skipped) |
| Blocks covered | 77,293 of 77,293 |
| Passages | 114,901: time_window 78,444, record_card 31,670, message 2,614, section 1,301, page 640, turn 232 |
| Tables | 961 tables, 3,243,151 rows, all loaded |
| Evidence | 51/52 facts; 174 strings in one passage, 138 in a SQL row, 0 split, 1 misread (GF20), 0 missing |
| Search probe (top 10) | BM25 174/174, median ~2 ms; built-in 111/174, median ~28 ms |
| Time | about 2.5 minutes in all (chunk 10 s, embed 40 s, load 36 s, indexes 31 s, tables 15 s) |
| Size | passages schema 865 MB, tables schema 704 MB (256-dim stand-in vectors) |
| Size with voyage-4 (estimate) | about 2.5 GB in all; vectors 1024-dim add about 0.8 GB |
| Embed tokens (estimate) | about 37M by word count x 1.3; Voyage's own count may be higher on logs |
