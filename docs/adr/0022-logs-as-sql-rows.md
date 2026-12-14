# ADR-0022: Log files become SQL rows, with daily summary cards

- Status: Accepted
- Date: 2026-12-14
- Decider: Bryan

## Context
After the first build of step 2, web access logs made 68% of all passages
(78,444 time windows, about 26M of 28M passage tokens). Log lines are
structured: each line has a time, a status, a path, a level. An analyst asks
"how many 503s in March?", which is a count, not a search for similar text.
Embedding millions of log lines costs tokens and gives answers the model
cannot add up.

> Bryan, 2026-12-14: "Add both to step 2" (in answer to: read logs into SQL
> rows with daily summary cards, and let the agent's SQL reach the new tables)

## Options considered
1. **Keep logs as time-window passages.** No new code. Most of the embed cost,
   and counts and averages are not possible.
2. **Load logs as rows in the ingest step** (after parsing). The parse store
   would still hold text blocks, so the coverage report and the evidence check
   would not see the rows.
3. **The parser reads logs into rows** (a log reader, one table per file). The
   parse store, the coverage report and the loader all see the same rows.

## Decision
Option 3.

1. **Three families**, found by pattern (80% of the first 200 lines must fit):
   web access (combined log format plus duration), application log (log4j:
   time, level, thread, logger, message; request id and HTTP fields picked out
   of the message) and syslog (RFC 3164; every KEY=VALUE pair of a firewall
   line becomes a column, with `kv_` in front of SQL words such as `in`).
2. **Typed columns.** A reader can give a SQL type per column (`timestamp`,
   `integer`, `bigint`, `numeric`). The loader casts; a value that does not fit
   is kept as NULL and counted. Every other table stays text.
3. **Nothing is lost.** A stack trace joins the row above it, and the row's
   source line becomes a range (`3-5`). A line that fits no pattern stays as a
   text block tagged `unmatched` and is counted in the coverage report.
4. **Daily summary cards.** One text card per log file per day: line count,
   levels or status codes, top paths or messages, busiest hour. The cards are
   passages, so a question in words still finds the right day.
5. **One view per family** (`log_web_access`, `log_app_log`, `log_syslog`) stacks
   the files, and the `message` column gets a keyword (GIN) index.
6. **Staleness guard.** The index remembers which parse it was built from.
   When the parse store changes, ingest stops and asks for `--fresh`, so old
   time windows never mix with new rows.

## Consequences
- Passages went from 114,901 to 49,816 and passage tokens from about 28M to
  about 2.65M. The voyage-4 run on Bryan's Mac is now about 3.5M tokens.
- 1.70M log rows can be counted, grouped and joined by SQL.
- Easier: a new log format is one class with a pattern, columns and types.
- Watch: the syslog year comes from the file name (syslog lines have none);
  the table is tagged `year-from-file-name`.
- Watch: BM25 found 168 of 171 evidence strings (was 174 of 174 before, on
  other passages); the misses are GF07, GF26 and GF51.
