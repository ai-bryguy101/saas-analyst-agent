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
- [x] H020 Answering-model adapters (O1: b, ADR-0024): `claude` (native SDK, prompt caching, thinking replayed) and `openai_compat` (DeepInfra Llama 3.1 8B by default; Ollama with `key_env: null`); price rows with source and date; per-call prompt-size guard; fake-reply tests (`tests/test_model_adapters.py`); setups `trails-*` and `pg-voyage-hybrid-{llama,haiku}`
- [x] H040 Embedding and image-reading spend in the monthly ledger (ADR-0025): one meter for `llm`, `embed` and `vision` calls; worst-case check before each paid call, one ledger line after; `voyage-4` price row; monthly double count fixed; tests `tests/test_spend_kinds.py`
- [x] H021 Written-answer grading by Bryan (O2): `harness grade` queue, marks reused for identical answers, scores and leaderboard recomputed from marks

## Phase H4: Run logger (L1 a, L2 c decided Dec 1; L3 narrowed Dec 2)
- [x] H025 [US7] Setup IDs (L2 c): hash plus `S001` label, assigned on first `check`, `ask` or `exam`; key in `results/setups/`, the `setups` table and `results/setup-key.csv`
- [x] H026 [US7] Run-log writer (L1 a): `results/agent_log.sqlite`, written after every exam run and every `ask`
- [x] H027 [US7] Row contents (L3, Dec 2): satisfactory, cost and seconds plus row keys, for exam answers and real-use asks; Bryan's later marks update the row
- [x] H028 [US7] `harness log rebuild` refills the database from run folders and the real-use log, labels unchanged
- [x] H029 [US7] Tests: one row per answered question; same setup, same ID; key clash caught; marks update rows

## Phase H5: SQL exam, SQL shown, plan first, profiler switch (decided Dec 10)
- [x] H030 [US8] `harness sql-exam load`: 10 lightly loaded tables from `data/raw` in schema `sqlexam`, read by a SELECT-only role
- [x] H031 [US8] 20 questions (6 easy, 7 medium, 7 hard) with traps listed; `harness sql-exam freeze` saves the answer key and schema text
- [x] H032 [US8] Grader: same rows in any order (unless ordered), columns matched by value, numbers within 0.01 or 0.01%
- [x] H033 [US8] SQL score in the run log (kind `sql`); `harness log` shows it next to the 52-fact exam
- [x] H034 [US8] Every answer keeps its queries (plan, SQL, rows, errors); `harness ask` prints them
- [x] H035 [US8] Plan first, always on: exam prompt and `run_sql(plan, sql)`; plan check warns, never blocks
- [x] H036 [US8] Automatic table profiler (`sql: {profiler: true}`), cached per database version, k nearest tables by embedder
- [x] H037 [US8] Tests: grader catches common mistakes; stand-ins 20/20 and 0/20; switch changes the ID only when on; exam text never in prompts
- [ ] H038 [US8] Real scores: Llama with the profiler on and off (H020 done; waits on the DeepInfra key and the server run)
- [ ] H039 SQL panel beside the answer on the website (spec 001 FR-014; waits on the website)

## Framework notes
- [ ] H022 [P] [US6] One note per slot in `docs/frameworks/`: how LangChain, LlamaIndex or LangGraph does it, what it saves, what it costs
- [ ] H023 [US6] Framework plug-ins where cheap (first candidates: a LangChain text splitter as a chunker, LangGraph as an agent loop). LangGraph loop done: `loop: langgraph`, ADR-0018; the LangChain splitter is still open

## Setup #1
- [ ] H024 `setups/setup-001-baseline.yaml` naming the D1 to D9 picks; filled in as the 001 phases add each real part
