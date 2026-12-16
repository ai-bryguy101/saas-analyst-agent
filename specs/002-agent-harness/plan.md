# Implementation Plan: Swappable agent harness

**Branch**: `claude/project-thread-ofnqev` | **Date**: 2026-12-01 | **Spec**: [spec.md](spec.md)
**Records**: ADR-0012 (harness design), ADR-0013 (build order)

## Summary
A small Python package, `harness`, that owns the flow of a question and holds
10 slots. Each slot is an interface; each part is a class that implements it
and registers itself under a name. A YAML setup file picks one part per slot.
Three commands drive it: `ask`, `exam` and `compare`. Fixed rails (citation
check, SQL guard, spend meter, trace, grader) sit outside the slots.

## Technical context

| Item | Choice |
|---|---|
| Language | Python 3.12 (ADR-0010) |
| Interfaces | `typing.Protocol` per slot; plain dataclasses for Passage, Answer, Trace |
| Setup files | YAML, checked with pydantic before anything runs |
| Part lookup | A registry: `@register("retriever", "hybrid_rrf")` on each part class |
| Commands | `harness ask`, `harness exam`, `harness compare`, `harness parts` |
| Results | `results/runs/<date>-<setup>/` with setup, answers, traces, scores; `results/leaderboard.csv` |
| Index cache | One index per fingerprint of tokenizer + chunker + embedder + store settings |
| Model access | O1 (Bryan, Dec 1): our own interface, native Claude adapter plus OpenAI-compatible adapter. Built Dec 16 as parts `claude` and `openai_compat` (ADR-0024) |
| Grader | O2 (Bryan, Dec 1): code checks for exact values; Bryan marks written answers with `harness grade`; marks stored in `results/grades.jsonl` |
| Run log | User story 7: one SQLite file (L1 a), hash ID plus label with a key (L2 c), right or not, cost and seconds (L3, Dec 2) |
| Cost | Price table per model in the repo, copied into every run record; each adapter also refuses a prompt above its `max_prompt_tokens` |

## How a question flows

```text
setup.yaml ──► frame loads 10 parts ──► index ready? (fingerprint) ──no──► build index:
                                                                        tokenizer → chunker → embedder → store
question ──► agent loop ──► answering model ◄──► tools ──► retriever ──► store
                                   │                         └► reranker
                                   ▼
                      answer + citations ──► citation check (rail) ──► answer shown
                                   │
                                   ▼
                      trace + cost + time ──► results/ ──► scorecard / leaderboard
```

Ingest-side slots (2, 3, 4, 7) change the index, so swapping one costs a
rebuild. Query-side slots (1, 5, 6, 8, 9, 10) swap instantly.

## Constitution check

| Principle | How the harness meets it |
|---|---|
| I. Evidence | Citation check is a fixed rail, not a slot |
| II. Documents are data | Tools slot can only list read-only tools; the SQL guard is a rail |
| III. Secure by default | Spend meter and caps are rails; keys read from the environment only |
| IV. Measured | The exam is built first and every run is recorded |
| V. Bryan decides | O1, O2 and L1 to L3 are his calls; paid runs need a budget flag; he grades written answers |
| VI. Simple parts | Each part is one small class behind one interface |
| VII. Reproducible | Run records pin setup, code version, model IDs and prices |

## Project structure

```text
backend/
  harness/
    slots.py          # the 10 interfaces
    types.py          # Passage, Citation, ToolCall, Answer, Trace
    registry.py       # @register and lookup
    setup.py          # YAML → checked setup
    frame.py          # builds or reuses the index, runs the loop
    rails/            # citations.py, sql_guard.py, spend.py, trace.py
    exam/             # load golden facts, grade, score, held-out split
    results.py        # run folders, leaderboard, compare
    cli.py            # ask, exam, compare, parts
  parts/
    stand_in/         # empty and perfect stand-ins for every slot
    llm/  embedder/  tokenizer/  chunker/  retriever/
    reranker/  store/  tools/  prompts/  loop/
setups/
  stand-in-empty.yaml
  stand-in-perfect.yaml
  setup-001-baseline.yaml   # D1 to D9 picks
results/
docs/frameworks/            # one note per slot
```

The app's API and site (001 plan, phase 4) call the same frame, so the website
and the exam always run the same code.

## Build phases

| Phase | Delivers | Cost |
|---|---|---|
| H1. Frame | Interfaces, registry, setup files, `parts` command | $0 |
| H2. Stand-ins and exam | Empty and perfect stand-ins, exam, scorecard, results folders, `compare` | $0 |
| H3. Real-use log | `ask` with thumbs up or down, rating in `compare` | $0 |
| H4. Run logger | One row per answered question in the run-log database, setup IDs | $0; built Dec 1 |
| Then 001 phases plug real parts in | See `specs/001-analyst-app/plan.md` | as there |

## Risks
- **Over-building the frame**: kept to what one setup needs plus swapping;
  nothing generic beyond the 10 slots.
- **Index rebuild cost**: re-embedding on every chunker change spends Voyage
  tokens; the fingerprint cache keeps each index once.
- **Unfair comparisons**: rails and grader are fixed, and the run record shows
  every difference between two runs.

## Status (Dec 1)
H1 to H4 are built and tested with stand-in parts (`backend/`, 17 tests).
Run from the repo root:

```bash
./harness parts
./harness exam setups/stand-in-perfect.yaml
./harness grade
./harness compare stand-in-perfect stand-in-perfect-one-shot stand-in-empty
./harness setups        # the key: each setup ID and label with its parts
./harness log           # run-log summary; `./harness log rebuild` refills it
```
