# ADR-0021: BM25 keyword search through pg_search; built-in ranking kept as an option

- Status: Accepted
- Date: 2026-12-14
- Decider: Bryan

## Context
ADR-0007 says search is hybrid: keyword search and vector search merged by
rank. Postgres can do keyword search two ways:

- **Built-in full text:** a `tsvector` column, a GIN index and `ts_rank_cd`.
  Free, in every Postgres. Its rank counts matches and closeness, but it has
  no IDF (it does not know that a rare word like an invoice number matters
  more than a common word).
- **BM25 through pg_search** (ParadeDB's extension): the ranking used by
  Elasticsearch and Lucene, with IDF and length normalization.

> Bryan, 2026-12-14: "Go with your picks"

## Options considered
1. Built-in only: nothing to install, weaker ranking.
2. BM25 only: better ranking, one more extension to install.
3. **BM25 as main, built-in kept as a swappable retriever**, both indexes on
   the same passages, so the exam can settle which one wins on our data.

## Decision
Option 3.

1. Retriever parts: `bm25`, `fulltext` (built-in) and `hybrid` (keyword +
   vector merged by reciprocal rank fusion, `keyword: bm25` by default, or
   `builtin`). The old `keyword` and `vector` parts stay.
2. The `postgres` store builds both keyword indexes every time, so one ingest
   serves every retriever.
3. Both keyword searches match ANY word of the query (OR), so the comparison
   is fair. Built-in uses `ts_rank_cd` normalization 1 (rank / (1 + log of
   length)); it scored best of 0, 1, 2, 8, 16, 32 on the evidence probe.
4. **No silent fallback.** If pg_search is missing, ingest stops with a clear
   message. It never quietly uses built-in ranking instead.

## Install and license checks (done on Dec 14)
- **Plain Postgres on Ubuntu 24.04 (x86-64), Postgres 16:** installed from
  ParadeDB's release `.deb` (0.26.5, then 0.27.2) plus `postgresql-16-pgvector`
  from apt. Needs `shared_preload_libraries = 'pg_search'` and a restart.
  This is the same system as the planned Hostinger KVM 2 (Ubuntu 24.04, x86).
  All tests pass on both versions.
- **Mac (Apple Silicon):** the `paradedb/paradedb` Docker image has arm64
  builds (tag `0.27.2-pg16` and others) with pg_search preloaded and pgvector
  installed. Not run on his Mac yet. ParadeDB's native macOS package lists
  macOS 15 and 26 only, so Docker is the route.
- **License:** pg_search is **AGPL-3.0** (my reading, not legal advice). Using it unchanged, even in a
  public app, needs nothing from us. If we change pg_search's own code and
  serve it over a network, we must publish those changes. Our app's code is
  separate and is not affected. pgvector is under the PostgreSQL license.

## Consequences
- First measurement (stand-in embedder, 174 evidence strings, top 10):
  BM25 found 174 of 174 in about 2 ms; built-in found 111 of 174 in about
  28 ms (median). This is a string probe, not the exam.
- One more extension to install on every machine and on the server.
- pg_search's SQL syntax changes between versions (`|||` and `pdb.score` in
  0.26+). Pin the version in Docker and on the server.
