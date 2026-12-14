# Implementation Plan: Chunk, embed and load (ingest step 2)

Spec: [spec.md](spec.md). Decision records: ADR-0020 (chunk router),
ADR-0021 (BM25 through pg_search, built-in kept as an option).

## Shape

```
.harness/parse/own_readers-<vision>/parse.sqlite   (step 1)
   │ blocks of one file, in order                 │ t_* tables
   ▼                                              ▼
chunker slot: router ── rules ──► message          tables.py ──► Postgres
   │                             time_window                     tables_<8 hex>.<table>
   │                             turn                            + tables_index
   │                             section                         (names cut to 63 bytes)
   │                             page
   │                             record_card
   │                             fallback_window
   ▼ passages (id, locator, seqs, tokens)
embedder slot (hashed_words stand-in, or voyage on his Mac)
   ▼
store slot: postgres ──► ix_<fingerprint>.passages
                          + GIN (built-in) + bm25 (pg_search) + HNSW (vectors)
   ▼
checks.py ──► coverage, evidence (52 facts), search probe ──► results/ingest/
```

## Files
| Path | What it does |
|---|---|
| `backend/parts/chunker/blocks.py` | the seven block chunkers and the line splitter |
| `backend/parts/chunker/router.py` | the router part, rule set `v1` |
| `backend/parts/store/postgres.py` | passages, both keyword searches, vector search, indexes |
| `backend/parts/retriever/simple.py` | `bm25`, `fulltext`, `hybrid` (RRF) added |
| `backend/parts/embedder/voyage.py` | voyage-4 over HTTP, batches, retries, token cap |
| `backend/harness/ingest/build.py` | `build` (resumable load) and `estimate` |
| `backend/harness/ingest/tables.py` | parse-store tables to Postgres |
| `backend/harness/ingest/checks.py` | evidence check and search probe |
| `backend/harness/cli.py` | `./harness ingest SETUP [--estimate --fresh --tables-only --skip-tables]` |
| `backend/harness/frame.py` | a Postgres setup builds its index through ingest |
| `setups/pg-standin-{bm25,fulltext,hybrid}.yaml` | free setups, one shared index |
| `setups/pg-voyage-hybrid.yaml` | the real embedder, for his Mac |
| `docs/setup/postgres.md` | install steps: Mac (Docker) and the server |
| `backend/tests/test_ingest.py` | 20 tests; the Postgres ones need HARNESS_PG_DSN |
| `backend/harness/parse/readers/logs.py` | log families to typed rows, daily cards (US6) |
| `backend/harness/analytics.py` | `analyst_reader`, table cards, table finder, profiler notes per table (US7) |
| `backend/harness/sqlexam/realgen.py` | the real-table SQL exam, written by code (US8) |
| `setups/pg-standin-analytics{,-profiler}.yaml` | agent SQL on the loaded tables, profiler off and on |
| `backend/tests/test_logs_analytics.py` | tests for US6 to US8 |

## Agent SQL on the loaded tables (US7)

```
question ──► table finder ──► top 6 table cards (or profiler notes) ──► model
              BM25 on card words                                         │ SQL
              + vectors, merged by rank                                  ▼
                                   SqlGuard: SELECT only, allowlist of loaded names
                                                                         ▼
                                   analyst_reader: READ ONLY, 5 s, this schema only
                                                                         ▼
                                   rows (max 20 to the model) + source_file/line
```

## Choices made in the build (mine, can change on Bryan's word)
- Passage ids are `<file>#b<first block>-<last block>`, with `.1`, `.2` when
  one block is cut in parts. They stay the same while the parse and the rule
  set stay the same.
- A title line goes on top of section and turn passages, so a passage from
  the middle of a page still says which page.
- `time_window` starts a new passage after a 60-minute quiet gap.
- One table schema per parse store, shared by all chunk setups.
- Split-file views merge only tables with the same columns and types; files
  whose columns drifted get a view of their own, or stay single tables.
- `find_tables` is 6: the real-table exam found the right table in the top
  6 every time, and 6 cards stay well inside the 4K context budget.
- Store setting `keyword` (default bm25) is only what `keyword_search` uses
  when a retriever names no method; the retriever decides.
