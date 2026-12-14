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

## Next (not this spec)
- [ ] Agent SQL over the new tables (guard, profiler, describe_schema)
- [ ] Test grid: chunk size x search depth (Dec 10 plan)
- [ ] Decide whether web access logs go to SQL rows instead of passages
