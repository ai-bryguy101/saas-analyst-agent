# ADR-0019: Parser as slot 11, own readers, labeled blocks and rows

- Status: Accepted (the 8 picks); details marked "my pick" can change on Bryan's word
- Date: 2026-12-11
- Decider: Bryan

## Context
ADR-0008 says which files we ingest. Until now the harness read only the first
200 KB of each trail file as UTF-8, and no slot owned parsing. The plan offered
8 picks for parsing (step 1 of ingest).

> Bryan, 2026-12-11: "Go with your picks"

## Options considered
1. **A library reader** (Unstructured or Docling): many formats at once, but
   it hides each format's quirks, adds heavy dependencies (Docling pulls in
   PyTorch models), and is weak on our legacy formats (EBCDIC, Lotus, dBase,
   IIF, X12, HL7).
2. **Own readers, one per file-type family**, on standard Python libraries:
   more code, but every quirk is fixed where it is found and tested.
3. Option 2 now, inside a swappable slot, so option 1 can be added later as a
   second part and compared on the same exam.

## Decision
Option 3.

1. **Slot 11, `parser`.** Parts: `raw_text` (the old behaviour, default) and
   `own_readers`. A setup without a parser line keeps its old setup ID; S001
   to S006 did not change.
2. **35 own readers**, one per family (text, logs, CSV, JSON, Office, PDF,
   mail, markup, data formats, legacy formats, archives, images).
3. **Labeled blocks** (kind, text or fields, locator, tags). Tabular sources
   become table rows with `source_file` and `source_line`, values as written.
4. **Type from the first bytes.** PDFs are routed per page: a text layer goes
   to pdfplumber, an image-only page to the image reader.
5. **Change detection** by SHA-256 plus reader name and version.
6. **Failures** are logged per file; the run carries on.
7. **Checks:** reader tests, count checks, garbage check, spot-check page and
   the 52-fact check.
8. **Image reader:** Haiku vision. Two fields: exact text (with
   `[crossed out: ...]` and `[unclear]`) and a description labeled as
   machine-written. Cached by page hash. Cost cap $2. A code check compares
   IDs read from images with IDs in structured records.

My picks inside these:
- **Store:** SQLite, one file per parser setup
  (`.harness/parse/own_readers-<vision>/parse.sqlite`). It needs no server.
  The Postgres load (ADR-0004) comes later with the same table shapes.
- **Image text is never corrected.** A confusable mismatch (letter O vs zero)
  is reported, not fixed, because the image might be right and the record
  wrong.
- **Stand-in image results** (`data/exam/vision_standin.json`) let tests and
  this box run with no key. Every block they make is tagged `stand-in` and
  says "Claude stand-in (not Haiku)".
- **Credentials** only on Bryan's Mac: `ant auth login` or `ANTHROPIC_API_KEY`
  in `.env` (git-ignored). Never in chat. An authentication error stops further
  calls in that run.

## Results (2026-12-11, stand-in image results)
| Check | Result |
|---|---|
| Files | 8,309: 8,308 parsed, 0 failed, 1 skipped (an empty file) |
| Kept | 77,293 blocks, 961 tables, 3,243,151 rows |
| Time and memory | about 70 s, peak about 0.5 GB; 3 s when nothing changed |
| Garbage over 2% | 0 files |
| 52-fact check | 51 of 52 strict; 312 of 313 strings found, 1 misread, 0 missing |
| Code check | 1 flag: the fax says P0465725 (zero), the EDI 850 says PO465725 (letter O) |
| Count checks | Task.csv 7,604, Account.csv 3,832, tickets 4,279: all match; stored rows match the files table for every file |
| Tests | 126 parsing tests; full suite 156 passed, 8 skipped |

The one miss is GF20, the trap in ADR-0008: the stand-in read the letter O
as zero. The code check catches it and names the EDI file that disagrees. The
real Haiku run will show whether Haiku makes the same mistake.

## Consequences
- Each new format quirk is a reader fix plus a test, and a raised reader
  version re-parses only that reader's files.
- The parse store is about 0.9 GB on disk; it is git-ignored and rebuilt by
  one command.
- The Haiku run (177 pages, estimate under $0.10) needs Bryan's key on his Mac.
- Text inside files stays data. The vendor-quote injection trap (GF51) is a
  plain block; no reader acts on text it reads.
- Later: chunkers read blocks, the SQL tools read rows, and a Docling part can
  be compared in the same slot.
