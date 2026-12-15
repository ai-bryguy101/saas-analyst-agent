# Answer key changelog

Changes to `data/GOLDEN_FACTS.yaml` after it was first written. Each change is
made at the source (`generator/golden.py`), so the key and the generator agree.
The raw data files did not change.

## 2026-12-14: GF04, GF05, GF15 (from Bryan's first grading pass)

Bryan graded the 13 written answers of the stand-in-perfect run. Two answers
did not match what the documents hold. One more needed a missing detail.

### GF04: board deck ARR vs finance ARR (made easier)

- **Problem.** The key said the $809,726 gap was "38 contracts signed on or
  before Dec 31 2019 whose subscriptions start in 2020". The generator counted
  those 38 from its own customer list, which includes Classic customers who
  moved to Ops Cloud. But the CRM Opportunity export has signed-not-started
  rows only for brand-new deals (19 deals, about $311K). No agent can rebuild
  38 or $809,726 from the files.
- **Bryan's choice (Dec 14):** "Make the question easier".
- **Fix.** The answer now asks only for what the documents show: the two ARR
  definitions (FIN ARR Definitions wiki page), the board deck's $30.36M
  contracted ARR, finance's $29,553,859 live ARR, and a gap of about $0.81M.
  The contract count is gone from the answer and from `values`. The Opportunity
  export left the trail; a trap note says why it can't rebuild the gap.
  Difficulty went from hard to medium.
- **Check.** `generator/verify.py` now re-derives GF04 from the deck and the
  close workbook.

### GF15: work orders in 2024 (wording)

- **Problem.** The key said 521 `wo_created` events was the count "before
  de-duplicating repeated deliveries". It is the count after. The raw count,
  with repeated deliveries, is 527.
- **Bryan's choice (Dec 14):** "the answer key can just say the right after count".
- **Fix.** The answer now says 521 events after removing repeated deliveries.
  Rogers Construction Co. is the top customer either way.
- **Check.** `generator/verify.py` now re-derives GF15 from the event files.

### GF05: billing v3 units (made complete)

- **Problem.** The answer was right, but it left out one group: the 57
  `credit_note` rows that refund imported ledger invoices are also in dollars
  (negative decimal strings), not cents.
- **Fix.** The answer names those 57 rows. The `verify` check counts them.
- **Grade.** Bryan asked Claude to confirm GF05. Claude checked it against the
  data and recorded it Right, with a note saying so.

### Grades recorded

`results/grades.jsonl` holds 11 Right marks: GF01, GF02, GF03, GF06, GF07,
GF08, GF09, GF10, GF11 and GF18 (Bryan, on the 2026-12-01 run) and GF05 (Claude,
on the new answer in the 2026-12-14 run).

On 2026-12-15 Bryan marked the new GF04 and GF15 answers Right ("Both right").
The stand-in-perfect rerun (2026-12-15-182121) now scores 52 of 52. The
2026-12-01 run still lists its old GF04, GF05 and GF15 answers as unmarked;
those answers follow the old key and are left as they are.
