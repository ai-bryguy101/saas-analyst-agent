# ADR-0020: A chunk router picks a chunker per block kind

- Status: Accepted
- Date: 2026-12-14
- Decider: Bryan

## Context
Step 1 (ADR-0019) turns every raw file into labeled blocks: kind, text,
locator, fields, tags. Step 2 cuts those blocks into passages for search.
One chunker cannot fit every shape: an email wants one passage per message, a
call transcript wants whole speaker turns, a log wants a time window, a wiki
page wants its headings. The question was where the choice "which chunker for
which block" should live.

> Bryan, 2026-12-14: "Go with your picks" (in answer to: add the router, and
> use BM25 as the main keyword search with built-in ranking kept as an option)

## Options considered
1. **Each reader also chunks.** No new part, but chunk tests need a re-parse
   (82 s and, with real vision, money), and chunk logic is spread over 35
   readers.
2. **One chunker per setup** (the old way: `fixed_window` for everything).
   Simple, but it cuts emails in half and glues unrelated records together.
3. **A router part in the chunker slot.** It reads each block's kind and
   fields and sends the block to one of seven chunkers. Parsed blocks are
   saved, so a chunk test reads the parse store and needs no re-parse.

## Decision
Option 3.

1. **Seven chunkers**, each also usable alone in a setup:
   `message` (one email per passage), `time_window` (chat and log lines, cut
   at `max_tokens` or a quiet gap of `gap_minutes`), `turn` (transcript turns,
   never cut inside a turn), `section` (documents by heading), `page` (PDF
   pages, scans, photos), `record_card` (one record per passage), and
   `fallback_window` (anything else).
2. **Rules are data.** A setup names a rule set (`rule_set: v1`, the
   default) or lists its own `rules` (kinds, optional fields, chunker). The
   first matching rule wins; no match goes to `fallback_window`.
3. **One size for all.** The router passes `max_tokens` (500) and `overlap`
   (50) to every chunker. These are the existing defaults of `fixed_window`;
   the test grid (later) will vary them.
4. **Tabular rows are not chunked.** They go to SQL tables (spec 004). A
   record block (for example one ticket) still becomes one text card.
5. **Every passage keeps its block numbers** (`seqs`), so a check can prove
   that every block lands in a passage.

## Consequences
- Easier: a chunk test is an ingest of about 2.5 minutes with the stand-in
  embedder, with no re-parse.
- Easier: a new file family gets the right chunker by its block kind alone.
- Watch: the index label (fingerprint) sees the rule set's name, not the
  rules. Never edit `v1` in place; add `v2`, or an old index would be reused.
- Watch: web access logs make 68% of all passages (78,444 time windows,
  26M of 28M tokens). They are structured lines, so a later option is to load
  them as SQL rows instead and embed far less. Decided in ADR-0022.
