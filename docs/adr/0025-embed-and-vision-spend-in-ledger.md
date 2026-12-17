# ADR-0025: Embedding and image-reading spend in the monthly ledger

- Status: Proposed (accepted when Bryan merges the branch)
- Date: 2026-12-17
- Decider: Bryan ("Add them to the ledger"); the details below are my defaults inside that choice

## Context
ADR-0005 set a $10 monthly cap. The spend meter (`harness/rails/spend.py`)
held it for the answer model only: a worst-case check before each call and
one line in `results/spend-ledger.csv` after it. Two other parts also make
paid calls:

- the embedder (`voyage-4`), which turns every passage into a vector, and
- the image reader (Claude Haiku), which reads scanned pages and images.

They had their own run limits (`cap_tokens`, `--cap`), but neither checked
the month nor wrote a ledger line. So the month total could read low, and
the cap could not stop a paid ingest or parse.

> Bryan, 2026-12-17: "Add them to the ledger"

## Options considered
1. **A separate ledger and cap per part.** Simple, but three caps do not add
   up to one $10 promise.
2. **One meter for every paid call, with a kind on each call.** Every paid
   call reads and writes the same ledger, so the month has one total.

## Decision
Option 2. The meter now takes `kind`: `llm`, `embed` or `vision`.

```
   embedder batch        image page          model call
        |                     |                   |
   meter.check(kind="embed")  meter.check(kind="vision")  meter.check()
        |   worst case + month total > $10 ?  -> BudgetExceeded, nothing sent
        v                     v                   v
    Voyage API            Haiku API          DeepInfra / Haiku
        |                     |                   |
   meter.record  ------>  results/spend-ledger.csv  <------  meter.record
   "embed/document"       "vision/page"             "exam/ask"
```

- **Before each paid call** the meter checks the call's worst case against
  the month total. A stop raises `BudgetExceeded` before the call, outside
  every retry loop, so it is never retried.
  - Embedder worst case: per text, the larger of words x 1.3 and one token
    per two characters.
  - Image worst case: width x height / 750 tokens from the PNG header (the
    API only shrinks images), plus 1,000 for the prompt, plus `max_tokens`
    of output. With no readable header: 10,000 input tokens.
- **After each paid call** the meter writes one ledger line. The first word
  of `what` is the kind (`embed/document`, `embed/query`, `vision/page`).
  The file format does not change.
- **The run budget (`--budget`) stays for the model only.** The embedder
  keeps `cap_tokens` and the image reader keeps `--cap` as their run limits.
  `Answer.cost_usd` is still the model cost only.
- **Prices come from `prices.yaml`.** New row `voyage-4` ($0.06 per million
  tokens, checked 2026-12-17). The image reader now reads the Haiku row
  there, not a copy in its own code. Stand-ins cost $0, need no row and
  write no line. Cache hits cost $0 and write no line.
- **Fail safe.** A paid part with no meter given makes one on the real
  ledger, so no paid call can skip the cap. The frame, `harness ingest` and
  `harness parse --vision haiku` give their parts one shared meter.
- **Bug fixed.** The monthly check added this run's spend twice (once from
  the ledger, once from the run total). Now it adds only spend that was never
  written to a ledger.

## Consequences
- One number for the month: `spend-ledger.csv` holds every paid call.
- The ledger records Voyage at list price. The first 200M tokens per
  account are free, so the ledger reads high for Voyage until that is used
  up. The cap is reached early, never late.
- A long embedding run can now stop partway when the month is full. The
  ingest prints the error and exits with code 2; a new month or a deleted
  ledger lets it go on.
- A parse that reaches the cap leaves the rest of the pages unread and
  marked `needs-image-reader`. `harness parse` prints why the calls stopped.
- Tests: `tests/test_spend_kinds.py` (17 tests, fake calls only, no keys).
- Watch: the worst-case rules above are estimates of an upper bound. If a
  real call uses more, the line still records what it cost, so the month can
  pass the cap by at most one call.
- Not done: the scorecard still shows model cost per question only. Embedding
  is paid once per index, not per question, so a per-question split would
  mislead. The ledger's `what` column gives the split per kind.
