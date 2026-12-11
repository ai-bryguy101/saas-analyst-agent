# Tasks: Parsing (ingest step 1)

Input: [plan.md](plan.md), [spec.md](spec.md). `[P]` = can run in parallel.
Paid steps are marked and need Bryan's yes.

## Phase P1: Slot and format ($0)
- [x] P001 [US5] Slot 11 `parser` in `slots.py`; default part `raw_text` keeps old setup IDs
- [x] P002 [US5] Run log gets a `parser` column; old rows read as `raw_text`
- [x] P003 Block, Table and Parsed types; ReadError
- [x] P004 Type from first bytes (`sniff.py`), with a tie-break on name for formats with no magic

## Phase P2: Readers ($0)
- [x] P005 [P] Text, log, CSV (title rows, delimiters, total rows, mixed encodings), JSON (duplicate keys, NaN, cut-off files, transcripts, chat)
- [x] P006 [P] Office: docx (tracked changes, hidden text), xlsx (hidden sheets, formulas), pptx, rtf, xls (BIFF)
- [x] P007 [P] PDF per page: text layer via pdfplumber, image-only pages to the image reader
- [x] P008 [P] Mail: mbox and eml, quoted-printable, attachments parsed as nested files
- [x] P009 [P] Markup: HTML, XML, hOCR, draw.io
- [x] P010 [P] Data: Parquet, Avro, protobuf stream, JSON Lines, X12 EDI, HL7 v2, LDIF, iCalendar, vCard, WebVTT
- [x] P011 [P] Legacy: EBCDIC records with copybook, mainframe print report, dBase, Lotus WK1, QuickBooks IIF, MySQL dump
- [x] P012 [P] Archives: zip, gzip
- [x] P013 [US4] Image reader: TIFF pages, JPEG, PNG; two-field output; description labeled

## Phase P3: Store, runs, reports ($0)
- [x] P014 [US1] SQLite store: files, blocks, tables_index, one table per source table, code_checks
- [x] P015 [US2] Change detection: new, changed, upgraded, same, gone, forced
- [x] P016 [US1] Coverage report: coverage.csv and summary.json (failed, skipped, garbage, tags)
- [x] P017 `./harness parse` with `--vision`, `--only`, `--force`, `--cap`, `--out`, `--no-checks`

## Phase P4: Checks ($0)
- [x] P018 [US4] Code check: IDs from images vs IDs in records, confusable characters
- [x] P019 [US3] 52-fact check over `data/exam/parse_evidence.yaml`
- [x] P020 [US3] Count checks: named files vs a second count; stored rows vs files table
- [x] P021 Spot-check page: one file per reader plus trap files
- [x] P022 Tests: 126 reader and core tests in `backend/tests/test_readers_*.py` and `test_parse_core.py`

## Phase P5: Real image reading (paid, needs Bryan's yes and his key on his Mac)
- [ ] P023 Bryan: `pip install -e 'backend[parse,vision]'`, then `ant auth login` (or `ANTHROPIC_API_KEY` in `.env`)
- [ ] P024 `./harness parse --vision haiku` (177 pages, estimate under $0.10, cap $2)
- [ ] P025 Compare Haiku with the stand-in: fact check, code check, character error rate on the answer key

## Later (other specs)
- Chunkers and the chunk router; embeddings; the Postgres load; a Docling parser part to compare.
