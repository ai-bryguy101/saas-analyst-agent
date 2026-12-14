# Postgres with pgvector and pg_search

The ingest step (spec 004) needs Postgres with two extensions:

- **pgvector**: stores vectors and finds the nearest ones (HNSW index).
- **pg_search** (ParadeDB, AGPL-3.0): BM25 keyword search.

Both were installed and tested on Dec 14 (Postgres 16, pg_search 0.26.5 and
0.27.2, pgvector 0.6.0). Pin the versions below; pg_search's query syntax
changes between versions.

## On a Mac (Apple Silicon): Docker

ParadeDB's image has Postgres, pgvector and pg_search, with pg_search already
loaded at start. It has arm64 builds. Docker Desktop must be installed first.

```bash
docker run --name analyst-pg \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD=pick-a-local-password \
  -e POSTGRES_DB=saas_analyst \
  -v analyst_pg_data:/var/lib/postgresql/data \
  -p 127.0.0.1:5432:5432 \
  -d paradedb/paradedb:0.27.2-pg16
```

`127.0.0.1:` keeps the database reachable from your Mac only. Then, in the
terminal where you run the harness:

```bash
export HARNESS_PG_DSN=postgresql://postgres:pick-a-local-password@localhost:5432/saas_analyst
./harness parse                                   # step 1, if not done on this Mac (about 1.5 min)
./harness ingest setups/pg-standin-bm25.yaml      # free: stand-in vectors, about 3 min
./harness exam setups/pg-standin-hybrid.yaml      # free: proves the agent reads from Postgres
```

Memory: the database needs about 1 GB of RAM while it builds indexes. The
whole database is about 1.5 GB on disk with stand-in vectors, and should stay
under 2 GB with voyage-4 vectors (estimate).

After `./harness parse` changes the parse store, ingest stops with a message.
Load again with `./harness ingest SETUP --fresh`.

The loader creates the role `analyst_reader` (no login, SELECT on the tables
schema only) and grants it to the user in `HARNESS_PG_DSN`, so the harness can
switch to it for the agent's SQL. That user needs the right to create roles
(the `postgres` user has it).

## On the server (Ubuntu 24.04, x86-64, e.g. Hostinger KVM 2)

```bash
sudo apt-get install -y postgresql-16 postgresql-16-pgvector
curl -LO https://github.com/paradedb/paradedb/releases/download/v0.27.2/postgresql-16-pg-search_0.27.2-1PARADEDB-noble_amd64.deb
sudo apt-get install -y ./postgresql-16-pg-search_0.27.2-1PARADEDB-noble_amd64.deb
echo "shared_preload_libraries = 'pg_search'" | sudo tee -a /etc/postgresql/16/main/postgresql.conf
sudo systemctl restart postgresql
```

Ingest creates both extensions itself (`CREATE EXTENSION IF NOT EXISTS`).
If one is missing, it stops and says which.

## The real embedder (costs tokens past the free tier)

Put the key in the repo's `.env` file (git-ignored), never in chat:

```bash
VOYAGE_API_KEY=...
```

Check the size first, then run:

```bash
./harness ingest setups/pg-voyage-hybrid.yaml --estimate   # free, no database
./harness ingest setups/pg-voyage-hybrid.yaml              # skips the tables already loaded
```

voyage-4 gives each account 200M free tokens; after that it costs $0.06 per
million (Voyage's page on Dec 10). The estimate for this corpus is about 37M
tokens. The setup's `cap_tokens` (150M) stops the run before it passes that.
If the run stops, run the same command again: it starts after the last loaded
file.
