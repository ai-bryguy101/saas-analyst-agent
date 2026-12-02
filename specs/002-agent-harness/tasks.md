# Tasks: Swappable agent harness

Input: [plan.md](plan.md), [spec.md](spec.md). `[P]` = can run in parallel.
`[USn]` = user story. Paid steps are marked and need Bryan's yes.

## Phase H1: Frame ($0)
- [x] H001 Package layout for `backend/harness/` and `backend/parts/`
- [x] H002 Shared types: Passage, Citation, ToolCall, Answer, Trace
- [x] H003 The 10 slot interfaces in `slots.py`, each with a docstring saying what a part must do
- [x] H004 [P] Registry with `@register(slot, name)` and lookup errors that list known parts
- [x] H005 [US1] Setup file schema; check every slot is filled with a known part
- [x] H006 [US1] Index fingerprint from tokenizer, chunker, embedder and store settings
- [x] H007 [US1] `frame.py`: load parts, build or reuse the index, run the loop
- [x] H008 [P] Rails: citation check, SQL guard, spend meter, trace logger
- [x] H009 [US1] `harness parts` lists every slot and its parts

## Phase H2: Stand-ins and exam ($0)
- [x] H010 [US5] Empty stand-ins for all 10 slots (fixed text, no calls)
- [x] H011 [US5] Perfect stand-in model that returns the answer key with its trail
- [x] H012 [US2] Load the 52 golden facts; fixed 15-fact held-out split
- [x] H013 [US2] Code grader: numbers, IDs, dates and source checks
- [x] H014 [US2] `harness exam` with resume, budget flag and cost estimate
- [x] H015 [US2] Run folders and leaderboard file
- [x] H016 [US3] `harness compare` with the slot differences between runs
- [x] H017 [US5] Tests: empty scores near 0, perfect scores 52 of 52

## Phase H3: Real-use log ($0)
- [x] H018 [US4] `harness ask` logs every question with cost, time and setup
- [x] H019 [US4] Thumbs up or down at the end of `ask`; rating shown in `compare`

## O1 and O2 (decided Dec 1)
- [ ] H020 Answering-model adapters (O1: b): native Claude adapter with prompt caching, OpenAI-compatible adapter for Ollama; price rows with source and date. Lands with 001 phase 3
- [x] H021 Written-answer grading by Bryan (O2): `harness grade` queue, marks reused for identical answers, scores and leaderboard recomputed from marks

## Phase H4: Run logger (L1 a, L2 c decided Dec 1; L3 narrowed Dec 2)
- [x] H025 [US7] Setup IDs (L2 c): hash plus `S001` label, assigned on first `check`, `ask` or `exam`; key in `results/setups/`, the `setups` table and `results/setup-key.csv`
- [x] H026 [US7] Run-log writer (L1 a): `results/agent_log.sqlite`, written after every exam run and every `ask`
- [x] H027 [US7] Row contents (L3, Dec 2): satisfactory, cost and seconds plus row keys, for exam answers and real-use asks; Bryan's later marks update the row
- [x] H028 [US7] `harness log rebuild` refills the database from run folders and the real-use log, labels unchanged
- [x] H029 [US7] Tests: one row per answered question; same setup, same ID; key clash caught; marks update rows

## Framework notes
- [ ] H022 [P] [US6] One note per slot in `docs/frameworks/`: how LangChain, LlamaIndex or LangGraph does it, what it saves, what it costs
- [ ] H023 [US6] Framework plug-ins where cheap (first candidates: a LangChain text splitter as a chunker, LangGraph as an agent loop)

## Setup #1
- [ ] H024 `setups/setup-001-baseline.yaml` naming the D1 to D9 picks; filled in as the 001 phases add each real part
