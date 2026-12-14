# Tasks: Chunk, embed and load (ingest step 2)

Input: [plan.md](plan.md), [spec.md](spec.md). Paid steps are marked and need
Bryan's yes.

## Phase C1: Chunking ($0)
- [x] C001 [US2] Seven block chunkers with one line splitter and real line locators
- [x] C002 [US2] Chunk router part with rule set `v1`; setup can give its own rules
- [x] C003 [US1] Coverage: every block's number is in a passage

## Phase C2: Postgres ($0)
- [x] C004 [US1] `postgres` store: passages table, resumable load (files_done), manifest
- [x] C005 [US4] GIN + bm25 + HNSW indexes built after the load
- [x] C006 [US1] Tables to `tables_<hash>` with 63-byte names and a name map
- [x] C007 [US4] Stop with a clear message when pg_search or pgvector is missing

## Phase C3: Search and embedding ($0)
- [x] C008 [US4] Retrievers `bm25`, `fulltext`, `hybrid` (RRF)
- [x] C009 [US5] `voyage` embedder: key from env or .env, batches, retries, cap (tested with a fake server)

## Phase C4: Command, checks, docs ($0)
- [x] C010 [US1] `./harness ingest SETUP`, `--estimate`, `--fresh`, `--tables-only`, `--skip-tables`
- [x] C011 [US3] Evidence check and search probe; reports in `results/ingest/`
- [x] C012 Setups `pg-standin-*` and `pg-voyage-hybrid`; exam runs on Postgres (39/52, 13 "why" to grade, as before)
- [x] C013 Install steps for the Mac (Docker) and the server; ADR-0020, ADR-0021

## Phase C5: On his Mac (paid step needs his yes)
- [ ] C014 Start Postgres with pg_search (docs/setup/postgres.md) and run the free setups
- [ ] C015 PAID if past the free tier: `./harness ingest setups/pg-voyage-hybrid.yaml` (estimate first)

## Phase C6: Logs as SQL rows ($0, ADR-0022)
- [x] C016 [US6] Log reader: web access, app log (stack traces join), syslog (KEY=VALUE columns); unmatched lines stay text
- [x] C017 [US6] Typed columns in the parse store and Postgres; values that do not fit are counted, kept as NULL
- [x] C018 [US6] Daily summary cards in place of log time windows; reader versions bumped so logs parse again
- [x] C019 [US6] Family views and a GIN index on `message`; ingest stops when the parse store is newer than the index

## Phase C7: Agent SQL on the loaded tables ($0, ADR-0023)
- [x] C020 [US7] `analyst_reader` role, read-only transaction, guard allowlist from the database
- [x] C021 [US7] Guard reads quoted names ("tables_index", "pg_sleep") like plain names
- [x] C022 [US7] Split-file views; table cards; table finder (BM25 + vectors, RRF)
- [x] C023 [US7] `describe_schema` by topic; profiler notes per table, cached; setups `pg-standin-analytics(-profiler)`
- [x] C024 [US8] `sql-exam make-real` and `check-real`; 21 questions, frozen rows
- [x] C025 Tests: log reader, guard, finder, setup IDs, Postgres load, views, role, cards, generator

## Next (not this spec)
- [ ] A real model adapter (DeepInfra Llama, Haiku) so the exams measure a model, not the stand-in
- [ ] Test grid: chunk size x search depth (Dec 10 plan)
