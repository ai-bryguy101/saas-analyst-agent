# saas-analyst-agent

[![tests](https://github.com/ai-bryguy101/saas-analyst-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/ai-bryguy101/saas-analyst-agent/actions/workflows/tests.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![Postgres + pgvector](https://img.shields.io/badge/store-Postgres%20%2B%20pgvector-336791)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

An AI analyst agent for a large, messy enterprise data estate. You ask a
question in plain English. The agent searches documents and runs SQL, then
answers with the exact file and line each fact came from.

> **ALL DATA IN THIS REPOSITORY IS SYNTHETIC.** Brindlecove Software, its
> customers, staff, emails, contracts and numbers are invented by a seeded
> program. Any resemblance to real companies or people is coincidental. Phone
> numbers use the reserved 555-01xx range, and every email address and web
> domain uses the reserved `.example` suffix. There are no real credentials;
> anything that looks like a key is a placeholder such as `REDACTED`.

## At a glance

```mermaid
flowchart LR
  A["data/raw<br/>~8,300 files, 66 sources<br/>PDF, Office, logs, Parquet, email"] --> B["Parser<br/>35 readers, type from first bytes"]
  B --> C["Chunk router<br/>7 chunkers by block kind"]
  B --> D["SQL tables<br/>rows keep source_file + source_line"]
  C --> E["Postgres<br/>pgvector + BM25 + full text"]
  E --> F["Agent harness<br/>11 swappable slots, one YAML per setup"]
  D --> F
  F --> G["Answer with citations"]
  F --> H["Exam: 52 graded facts<br/>+ run log per setup ID"]
```

| | |
|---|---|
| **Data** | Seeded generator: ~221 MB, ~8,300 files, 52 answer-key facts, 4 hidden cross-source patterns |
| **Ingest** | 35 file readers, chunk router with 7 chunkers, hybrid search (vector + BM25 + full text) |
| **Agent** | 11 swappable slots (LLM, embedder, chunker, retriever, reranker, store, tools, prompts, loop, parser...) set in YAML |
| **SQL** | Read-only role, table finder, and a separate SQL exam scored against gold rows |
| **Evaluation** | Fixed 52-fact exam with code checks plus human grading; every run logged to SQLite by setup ID |
| **Process** | GitHub Spec Kit specs (`specs/`) and 25 architecture decision records (`docs/adr/`) |
| **Tests** | 237 unit tests (`backend/tests`), run on every push |

## What is here

| Path | What it is |
|---|---|
| `docs/COMPANY_BIBLE.md` | The fake company: history, products, prices, people, systems by era, ID schemes |
| `generator/` | Seeded Python program that builds the whole data estate |
| `data/raw/` | The generated "proprietary" files, ~221 MB, ~8,300 files, 66 source folders |
| `data/CATALOG.md` | Map of every source: format, era, encoding, quirks. Starts with what to review |
| `data/GOLDEN_FACTS.yaml` | 52 answer-key questions and 4 planted cross-source patterns, each with a trail of files and the traps along the way |
| `docs/answer-key-changelog.md` | Every change to the answer key after it was first written, and why |

## Regenerate and verify

```bash
pip install -r requirements.txt
python -m generator            # seed 42 -> data/raw/ and data/GOLDEN_FACTS.yaml (~80 s)
python -m generator.verify     # re-derives 33 golden answers and 2 patterns by parsing the raw files
```

The same seed gives byte-identical files on every run. Options:
`--seed N`, `--out DIR`, `--scale 0.25` (fewer customers), `--only crm billing`.

## The agent harness

The agent is built inside a swappable frame (spec `specs/002-agent-harness`,
ADR-0012): 11 slots, each holding one part named in a YAML setup file, with
fixed rails for citations, SQL, spend and grading. Every slot can run on free
stand-in parts, and the real model adapters (Llama 3.1 8B, Claude Haiku 5.5,
ADR-0024) plug into the same slots.

```bash
pip install pydantic PyYAML              # the harness needs only these two
./harness parts                          # every slot and its parts
./harness exam setups/stand-in-perfect.yaml
./harness grade                          # mark written answers right or wrong
./harness compare stand-in-perfect stand-in-perfect-one-shot stand-in-empty
pip install -e 'backend[langgraph]'      # only for setups with loop: langgraph (ADR-0018)
./harness exam setups/stand-in-perfect-langgraph.yaml
./harness setups                         # setup IDs and labels, with their parts
./harness log                            # run-log summary per setup
PYTHONPATH=backend python3 -m unittest discover -s backend/tests
```

Run folders, the leaderboard and grading marks live in `results/`. Every
answered question also gets a row in `results/agent_log.sqlite` (tables
`answers` and `setups`, view `setup_summary`), tied to its setup's ID; the key
from each ID to its parts is in `results/setups/` and `results/setup-key.csv`.

## Parsing (step 1 of ingest)

Slot 11, the parser (spec `specs/003-parsing`, ADR-0019), turns every raw file
into labeled blocks (kind, text, location, tags) and table rows that keep
`source_file` and `source_line`. 35 own readers, one per file-type family; the
type comes from the first bytes, not the file name.

```bash
pip install -e 'backend[parse]'          # PDF, Office, Parquet, Avro and HTML libraries
./harness parse                          # parse data/raw, then the code, fact and count checks
./harness parse --vision haiku           # Haiku reads the 177 image pages (estimate under $0.10; cap $2)
```

`--vision haiku` needs `pip install -e 'backend[vision]'` and a Claude sign-in
on your own machine: `ant auth login`, or `ANTHROPIC_API_KEY` in a `.env` file
(git-ignored; see `.env.example`). Without it, the default `--vision standin`
uses saved stand-in results, labeled as such. The parse store is
`.harness/parse/own_readers-<vision>/parse.sqlite` (about 0.9 GB, git-ignored);
reports are in `results/parse/`, with `spotcheck.html` showing each sample file
beside what the parser kept. A second run re-reads only files whose SHA-256 or
reader version changed.

## Chunk, embed and load (step 2 of ingest)

Spec `specs/004-chunk-embed-load`, ADR-0020 and ADR-0021. A chunk router reads
each parsed block's kind and picks one of seven chunkers (email message, time
window, speaker turns, sections, pages, record cards, fallback). Passages go
to Postgres with a vector (pgvector) and two keyword indexes: BM25
(pg_search) and Postgres's built-in full text. Table rows go to SQL tables
that keep `source_file` and `source_line`.

```bash
export HARNESS_PG_DSN=postgresql://postgres:PASSWORD@localhost:5432/saas_analyst
./harness ingest setups/pg-standin-bm25.yaml --estimate   # passage counts and embed cost, no database
./harness ingest setups/pg-standin-bm25.yaml              # load, then coverage, 52-fact and search checks
./harness exam setups/pg-standin-hybrid.yaml              # the agent reads from Postgres
```

Log files are read into SQL rows (ADR-0022), and the agent's SQL can reach
every loaded table through a read-only role and a table finder (ADR-0023):

```bash
./harness ask setups/pg-standin-analytics.yaml "How many web requests returned 503 in March 2025?"
./harness sql-exam make-real setups/pg-standin-analytics.yaml    # write the real-table SQL exam from the database
./harness sql-exam check-real setups/pg-standin-analytics.yaml   # gold rows still match? finder recall
./harness sql-exam run setups/pg-standin-analytics.yaml          # score a setup on it
```

After a new parse, load again with `--fresh` (ingest stops and says so).

Install steps for Postgres with both extensions (Mac via Docker, Ubuntu
server via packages) are in `docs/setup/postgres.md`. Reports are in
`results/ingest/`. The three `pg-standin-*` setups share one index; they
differ only in the retriever (`bm25`, `fulltext`, `hybrid`).

## Status

Built so far: the data generator, the swappable harness, the parser, chunking,
Postgres loading with hybrid search, log files as SQL rows, and the SQL exam.
Every slot can still run on free stand-in parts, so the whole pipeline is
testable without API keys. The real model adapters are built (ADR-0024):
Llama 3.1 8B on DeepInfra (main) and Claude Haiku 5.5 (backup). Next: a first
real exam run on the server, then the analyst website.

To try a real model, put its key in `.env` (see `.env.example`), then ask one
question. The harness prints the estimate first and needs `--budget`:

```
./harness ask setups/trails-llama.yaml "Why do customers churn?" --budget 0.05
pip install -e 'backend[claude]'      # Haiku only
./harness ask setups/trails-haiku.yaml "Why do customers churn?" --budget 0.05
```

Decisions are recorded as we go using the Spec Kit workflow:

- Constitution (the project's rules): `.specify/memory/constitution.md`
- Spec for the end-to-end analyst app: `specs/001-analyst-app/spec.md`
- Decision records: `docs/adr/`

## License

Code is MIT licensed (see `LICENSE`). The generated data is synthetic and
free to reuse with the code.
