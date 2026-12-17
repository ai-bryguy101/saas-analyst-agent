# Architecture Decision Records

One file per significant decision, numbered in order. Each records the
context, the options considered, the choice and its consequences, so anyone
(including an interviewer) can see why the system looks the way it does.

Status values: **Proposed** (written, waiting on Bryan), **Accepted**,
**Superseded by ADR-NNNN**.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-record-decisions-and-use-spec-kit.md) | Record decisions as ADRs; follow GitHub Spec Kit | Accepted |
| [0002](0002-fictional-saas-company-public-repo.md) | Fictional SaaS company; public repo | Accepted |
| [0003](0003-synthetic-data-conventions.md) | Reserved domains and committed data | Proposed |
| [0004](0004-postgres-pgvector-with-scaling-benchmark.md) | Postgres + pgvector now; benchmark decides when to add DuckDB | Accepted |
| [0005](0005-haiku-own-loop-10-dollar-cap.md) | Claude Haiku 5.5, our own loop, $10 a month cap | Accepted; model superseded by ADR-0014 |
| [0006](0006-voyage-4-embeddings.md) | Voyage AI voyage-4 embeddings | Accepted |
| [0007](0007-retrieval-and-citations.md) | Shape-aware passages, hybrid search, server-checked citations | Accepted |
| [0008](0008-ingestion-scope-with-vision.md) | Text, OCR and legacy formats plus images read by a vision model | Accepted |
| [0009](0009-invite-link-per-employer.md) | Invite link per employer plus bot check | Accepted |
| [0010](0010-fastapi-react-stack.md) | FastAPI + React (TypeScript) | Accepted |
| [0011](0011-eval-plan.md) | Free checks on every change, full eval before merge | Accepted |
| [0012](0012-swappable-agent-harness.md) | Swappable agent harness: 10 slots, fixed rails | Accepted (O1, O2, L1 to L3 decided); slot 11 added by ADR-0019 |
| [0013](0013-build-order-frame-first.md) | Build order: frame and scorecard first | Accepted |
| [0014](0014-llama-3-1-8b-main-model-haiku-backup.md) | Llama 3.1 8B Instruct via DeepInfra is the main model; Haiku is a backup | Accepted |
| [0015](0015-context-budget-4k.md) | Context window plan: 4,000-token budget (8,000 tested later), context builder part | Accepted |
| [0016](0016-sql-exam-and-sql-shown.md) | 20-question SQL exam scored per setup; SQL shown beside the answer | Accepted |
| [0017](0017-plan-first-sql-and-table-profiler.md) | Plan-first SQL always on; automatic table profiler as a setup switch | Accepted |
| [0018](0018-langgraph-loop-option.md) | LangGraph as a second agent loop, measured on the same exam | Accepted |
| [0019](0019-parser-slot-own-readers.md) | Parser as slot 11: own readers, labeled blocks and rows, Haiku image reader with code check | Accepted |
| [0020](0020-chunk-router.md) | A chunk router picks one of seven chunkers per block kind | Accepted |
| [0021](0021-keyword-search-bm25-pg-search.md) | BM25 keyword search through pg_search; built-in ranking kept as an option | Accepted |
| [0022](0022-logs-as-sql-rows.md) | Log files become SQL rows, with daily summary cards | Accepted |
| [0023](0023-agent-sql-on-analytics-tables.md) | The agent's SQL reaches the loaded tables, read-only, through a table finder | Accepted |
| [0024](0024-model-adapters.md) | Two model adapters: OpenAI-compatible (Llama on DeepInfra) and native Claude (Haiku) | Proposed |
| [0025](0025-embed-and-vision-spend-in-ledger.md) | Embedding and image-reading spend in the monthly ledger | Proposed |

Hosting (D7) is deferred by Bryan (Dec 1) and gets the next free number once chosen.
The harness's run-logger choices L1 to L3 are recorded in ADR-0012 and `specs/002-agent-harness/spec.md`.

## Template

```markdown
# ADR-NNNN: Title

- Status: Proposed | Accepted | Superseded by ADR-NNNN
- Date: YYYY-MM-DD
- Decider: Bryan

## Context
What forces are at play.

## Options considered
1. Option A: pros, cons, cost.
2. Option B: ...

## Decision
What was chosen, in one or two sentences.

## Consequences
What gets easier, what gets harder, what we must watch.
```
