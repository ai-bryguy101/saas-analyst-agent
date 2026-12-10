# ADR-0014: Llama 3.1 8B Instruct via DeepInfra is the main model; Haiku is a backup

- Status: Accepted
- Date: 2026-12-10
- Decider: Bryan
- Supersedes: the model choice in ADR-0005. The loop and the $10 cap in ADR-0005 stay.

## Context
ADR-0005 picked Claude Haiku 5.5. On Dec 10 Bryan chose a smaller open model
as a challenge. A small model is cheaper, but it reasons less well and loses
facts in long prompts sooner. ADR-0015 covers how we keep its prompts short.

> Bryan, 2026-12-10: "We are going to challenge ourselves using Llama 3.1 8B Instruct via DeepInfra $0.02 / as our model"

> Bryan, 2026-12-10: "Haiku will be a back up we may chose to test against it at a later time"

## Options considered
1. Keep Claude Haiku 5.5 as the main model (ADR-0005).
2. Llama 3.1 8B Instruct, hosted by DeepInfra, called through the
   OpenAI-compatible adapter (model socket B, ADR-0012).
3. Llama 3.1 8B run locally. Not chosen now. Bryan's MacBook Air M5 (16 GB)
   can run it at 4-bit, and socket B keeps this possible later.

## Decision
- Main model: **Llama 3.1 8B Instruct on DeepInfra**, through the
  OpenAI-compatible adapter (socket B).
- Price: DeepInfra's listing, as relayed on Dec 10, is $0.02 per million input
  tokens and $0.05 per million output tokens, with a 128K-token window. We
  check this on DeepInfra's own model page, and record the source and date,
  before the price row goes into `backend/harness/prices.yaml`.
- Backup: **Claude Haiku 5.5** stays as a second setup, for a later
  side-by-side exam. Nothing runs on it now.
- Cap: the **$10 a month** cap from ADR-0005 stays, in code and on the
  provider account.
- Key: Bryan creates the DeepInfra API key. It lives only in his environment
  (an environment variable). It never goes in the repo, a setup file, a log or
  a run folder.

## Consequences
- Cost per question drops a lot. At the listed price, 4,000 tokens in and
  500 out cost about $0.0001 per model call.
- Quality risk goes up. An 8B model is weaker at multi-step tool use, at
  spotting traps (stale drafts, unit mix-ups, the GF51 hidden instruction),
  and at facts in the middle of a long prompt. The exam shows by how much.
- Tool calling through DeepInfra's OpenAI-compatible API must be tested when
  the adapter is built. If it is unreliable, the loop part may need a
  simpler tool format.
- A Llama 3.1 8B vs Haiku scorecard on the same 52 facts becomes a cheap,
  concrete interview story.
- Nothing is built yet. The DeepInfra part waits for Bryan's go-ahead.
