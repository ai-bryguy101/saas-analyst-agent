# Tasks: Swappable agent harness

Input: [plan.md](plan.md), [spec.md](spec.md). `[P]` = can run in parallel.
`[USn]` = user story. Paid steps are marked and need Bryan's yes.

## Phase H1: Frame ($0)
- [ ] H001 Package layout for `backend/harness/` and `backend/parts/`
- [ ] H002 Shared types: Passage, Citation, ToolCall, Answer, Trace
- [ ] H003 The 10 slot interfaces in `slots.py`, each with a docstring saying what a part must do
- [ ] H004 [P] Registry with `@register(slot, name)` and lookup errors that list known parts
- [ ] H005 [US1] Setup file schema; check every slot is filled with a known part
- [ ] H006 [US1] Index fingerprint from tokenizer, chunker, embedder and store settings
- [ ] H007 [US1] `frame.py`: load parts, build or reuse the index, run the loop
- [ ] H008 [P] Rails: citation check, SQL guard, spend meter, trace logger
- [ ] H009 [US1] `harness parts` lists every slot and its parts

## Phase H2: Stand-ins and exam ($0)
- [ ] H010 [US5] Empty stand-ins for all 10 slots (fixed text, no calls)
- [ ] H011 [US5] Perfect stand-in model that returns the answer key with its trail
- [ ] H012 [US2] Load the 52 golden facts; fixed 15-fact held-out split
- [ ] H013 [US2] Code grader: numbers, IDs, dates and source checks
- [ ] H014 [US2] `harness exam` with resume, budget flag and cost estimate
- [ ] H015 [US2] Run folders and leaderboard file
- [ ] H016 [US3] `harness compare` with the slot differences between runs
- [ ] H017 [US5] Tests: empty scores near 0, perfect scores 52 of 52

## Phase H3: Real-use log ($0)
- [ ] H018 [US4] `harness ask` logs every question with cost, time and setup
- [ ] H019 [US4] Thumbs up or down at the end of `ask`; rating shown in `compare`

## After O1 and O2 are answered
- [ ] H020 Answering-model adapters as chosen in O1
- [ ] H021 Written-answer grader as chosen in O2 (paid; Bryan's yes per run)

## Framework notes
- [ ] H022 [P] [US6] One note per slot in `docs/frameworks/`: how LangChain, LlamaIndex or LangGraph does it, what it saves, what it costs
- [ ] H023 [US6] Framework plug-ins where cheap (first candidates: a LangChain text splitter as a chunker, LangGraph as an agent loop)

## Setup #1
- [ ] H024 `setups/setup-001-baseline.yaml` naming the D1 to D9 picks; filled in as the 001 phases add each real part
