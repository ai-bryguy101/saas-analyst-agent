# ADR-0015: Context window plan: 4,000-token budget and the context builder

- Status: Accepted
- Date: 2026-12-10
- Decider: Bryan

## Context
A model's context window is all the text it reads in one call: the system
prompt, the question, tool results and earlier steps. Llama 3.1 8B
(ADR-0014) accepts 128K tokens. Small models get worse well before that
limit. Facts in the middle of a long prompt are missed first ("lost in the
middle"). So we plan as if the usable window is much smaller.

Bryan, 2026-12-10: "we need to gameplan how we will be managing and getting
the most out of our context window and limiting it as much as possible to
ensure we don't suffer from loss in the middle". On the budget question:

> Bryan, 2026-12-10: "WE will test at both but start with 4K"

"Both" means 4,000 and 8,000 tokens per call. He then confirmed the whole plan:

> Bryan, 2026-12-10: "Confirm the context plan"

## Decision (Bryan)
### Budget
- Every model call has a hard budget. It starts at **4,000 tokens**.
- An **8,000-token** setup is tested later against it on the same exam.
- My reading, open to change: the budget counts what we send (system prompt,
  messages, tool results). The answer's own length is capped separately by
  `max_tokens`.

### Levers (all decided)
These came from the plan posted on Dec 10, which Bryan confirmed in full.
1. Count tokens before every call and trim until the call fits the budget.
2. Retrieve 24 candidates, rerank, keep only the top 4 to 5 passages.
3. Inside each passage, keep the sentences that match the question.
4. Order: best passage first, second best last, weaker ones in the middle.
   Repeat the question at the very end.
5. Between loop steps, replace old search results with a short note (for
   example "searched churn notes, P3 and P7 useful"). Keep only passages the
   agent marks as useful.
6. SQL returns at most 20 rows, totals before raw rows.
7. Remove duplicate passages, such as quoted email replies.
8. Lean prompt: short system prompt, short tool descriptions, short passage
   labels like [P3].
9. Log the tokens of every call.
10. A "middle test": the same right passage placed first, in the middle and
    last. The score should not drop when it sits in the middle.
11. A new swappable part, a **context builder**, holds levers 1 to 5, so
    "best at the edges" can be tested against plain ranked order, and 4
    passages against 8.

## Consequences
- 4,000 tokens is tight. The stand-in `whole_file` chunker makes passages of
  up to 2,000 tokens, so two passages fill the budget. Real runs need the
  shape-aware chunker (ADR-0007) or smaller windows.
- The current `tool_loop` keeps every earlier tool result in the messages.
  At 4,000 tokens it would overflow after one or two searches. Lever 5, or a
  loop that drops old results, is needed before real runs.
- The budget becomes a setup setting, so it is part of the setup ID and the
  4K and 8K setups log as separate setups.
- The token log (lever 9) adds columns or a run-folder file. The lean run
  log (ADR-0012) keeps only right, cost and seconds, so per-call tokens would
  live in the run folders unless Bryan says otherwise.
- The middle test (lever 10) becomes an exam variant: same facts, the right
  passage moved to a fixed position.
- Nothing is built yet. The context builder waits for Bryan's go-ahead.
