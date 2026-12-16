# ADR-0024: Two model adapters: OpenAI-compatible (Llama on DeepInfra) and native Claude (Haiku)

- Status: Proposed (accepted when Bryan merges the branch)
- Date: 2026-12-16
- Decider: Bryan (O1 on Dec 1, ADR-0014 on Dec 10); the details below are my defaults inside those choices

## Context
O1 (Dec 1) chose our own model interface with two adapters: the native
Claude API and the OpenAI-compatible format. ADR-0014 (Dec 10) made Llama
3.1 8B Instruct on DeepInfra the main model and Claude Haiku 5.5 the backup,
under the $10 monthly cap. Until now only the free stand-ins filled the
answering-model slot (task H020 open).

> Bryan, 2026-12-16: "Use the server" (the real exams run on his OVH server,
> not his Mac; these adapters are the step before that)

## Options considered
1. **One library for every model** (LiteLLM or LangChain chat models). Less
   code, but a large dependency, and it hides what is sent and billed.
2. **OpenAI-compatible format for both.** Anthropic has an OpenAI-compatible
   endpoint, but it drops thinking blocks and prompt-cache control.
3. **Two small adapters of our own.** One plain HTTP adapter for any
   OpenAI-compatible server, one adapter on the official `anthropic` package.

## Decision
Option 3, as two parts in the answering-model slot.

```
            our Message list + ToolSpecs
                        |
          +-------------+-------------+
          |                           |
   openai_compat                    claude
   (urllib, no new package)         (official anthropic SDK)
          |                           |
   POST /chat/completions        messages.create
   DeepInfra, Ollama, vLLM       Haiku 5.5
          |                           |
          +-------------+-------------+
                        |
       ModelReply: text, tool calls, usage, stop reason
                        |
       loop -> spend meter (check before, record after) -> trace
```

1. **`openai_compat`** (default: DeepInfra, `meta-llama/Meta-Llama-3.1-8B-Instruct`).
   - The model ID is `provider:model`, so the same open model on two hosts
     has two price rows.
   - It retries 429, 5xx and network errors with growing waits; other errors
     stop the run at once.
   - Llama sometimes writes a tool call as JSON text. `text_tool_calls: true`
     reads it as a call only when it names an offered tool.
   - Arguments that are not valid JSON become a call named
     `invalid_tool_call`. The tools answer "Unknown tool", so the model sees
     the error and can try again.
   - A reply cut off by `max_tokens` runs no tools.
   - A reply with no usage numbers is counted high, never as zero.
   - `key_env: null` serves a local server with no key (Ollama).
2. **`claude`** (default: `claude-haiku-5-5`, effort `medium`; the setups use `low`).
   - Thinking is adaptive (on). Thinking blocks must go back unchanged, so
     the reply keeps a plain-data copy of its blocks (`ModelReply.raw`, then
     `Message.raw`) and the next call replays it.
   - All tool results of a turn go back in one user message.
   - Prompt caching is on (`cache: true`); cache reads and writes are logged
     and priced.
   - Refused or cut-off replies run no tools.
3. **Keys.** `DEEPINFRA_API_KEY`, `ANTHROPIC_API_KEY` (or `ant auth login`)
   and `VOYAGE_API_KEY` come from the environment or the git-ignored `.env`
   (`harness/net.py`). They never go in a setup file, a log, an error or a
   run folder. Errors pass through a redact step.
4. **Spend guards, in order.**
   - The price row must exist, with its source and date (`prices.yaml`).
   - `harness ask` and `exam` print an estimate and need `--budget`.
   - Before every call, the meter checks the run budget and the $10 monthly
     cap against a high guess of the prompt (now counting tool definitions
     and tool-call arguments, at 3 characters a token).
   - Each adapter refuses a prompt above `max_prompt_tokens` before sending.
     For Haiku this is 90,000: above 100,000 tokens Haiku 5.5 costs five
     times more, and the price row covers the cheaper rate only.
   - After every call, the real cost goes to `results/spend-ledger.csv`.
5. **Prices checked on 2026-12-16.**
   - Llama 3.1 8B Instruct on DeepInfra: **$0.03 in, $0.05 out** per million
     (ADR-0014 quoted $0.02 in; the model page now says $0.03).
   - The Turbo version (8-bit weights): $0.02 in, $0.04 out. Row added, not used.
   - Haiku 5.5: $0.10 in, $0.50 out, cache reads $0.01, 5-minute cache writes $0.125.
6. **Setups.** `trails-llama` and `trails-haiku`: the trail files in memory,
   a few-cents first check of each key, no database. `pg-voyage-hybrid-llama`
   and `pg-voyage-hybrid-haiku`: the real setups, sharing the voyage-4 index
   with `pg-voyage-hybrid`.

## Consequences
- The 52-fact exam and the SQL exam (H038) can now run on a real model, on
  the server, with Bryan's keys and budget flag.
- No new package for Llama. Haiku needs `pip install -e 'backend[claude]'`.
- All tests use fake replies: no key, no network, no cost.
- Watch: `tool_loop` keeps every tool result in the prompt. A long question
  can pass ADR-0015's 4K budget well before it hits `max_prompt_tokens`.
  The context-builder part (ADR-0015) is the next step to fix that.
- Watch: a retry after a timeout can bill a request twice if the server had
  already answered it. Each call costs well under a cent, and the ledger
  records only replies that arrived, so the ledger can read slightly low.
- Watch: retries and timeouts are part settings, so they are part of the
  setup ID. Changing them makes a new setup.
- Watch: Haiku's thinking counts as output, so its setups use
  `max_tokens: 4000` and a higher cost estimate.
