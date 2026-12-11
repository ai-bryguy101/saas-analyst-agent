# Feature Specification: Parsing (ingest step 1)

**Feature branch**: `claude/project-thread-0n8dsz`
**Created**: 2026-12-11
**Status**: Built with stand-in image results; real Haiku run waits for Bryan's
key on his Mac.
**Input**: Bryan, Dec 11: "Go with your picks", in answer to the parsing plan
(8 picks, listed in section 3). Decisions are in ADR-0019.

Parsing is step 1 of ingest (ADR-0008). It stops at labeled blocks and table
rows. Chunkers, embeddings and the Postgres load come later.

## 1. User scenarios and testing

### User story 1: Parse the whole corpus with one command (P1)
Bryan runs `./harness parse`. Every file in `data/raw` becomes labeled blocks
and table rows in the parse store, and a coverage report says what happened
to each file.

**Acceptance**
1. Every file gets a row in the `files` table: parsed, failed or skipped,
   with its reader, reader version and SHA-256.
2. A reader that fails on one file is logged with its error; the run goes on.
3. The coverage report lists failed and skipped files and their reasons.

### User story 2: Only changed files are parsed again (P1)
**Acceptance**
1. A second run with no changes parses nothing ("same").
2. A changed file (new SHA-256) is parsed again ("changed").
3. A raised reader version parses that reader's files again ("upgraded").
4. A deleted file loses its rows ("gone").

### User story 3: Evidence survives parsing (P1)
**Acceptance**
1. For each of the 52 golden facts, the evidence strings in
   `data/exam/parse_evidence.yaml` are found in the blocks or rows of the
   named file (the 52-fact check).
2. Row counts for named files match a second count made straight from the raw
   bytes; stored rows match the `files` table for every file.
3. No file has more than 2% garbage characters in its blocks.

### User story 4: Images are read, and their IDs are checked (P1)
**Acceptance**
1. Each image page becomes an `image_text` block (exact text, with
   `[crossed out: ...]` and `[unclear]` marks) and a `machine_description`
   block that says which model wrote it.
2. IDs read from images are compared with IDs in structured records. A
   difference in confusable characters (letter O vs zero, I vs 1, S vs 5) is
   reported in `code_checks`. The image text itself is not changed.
3. The Haiku reader runs with Bryan's own credentials on his Mac, caches by
   page hash and stops at a $2 cap. Tests use stand-in results, labeled as
   stand-ins.

### User story 5: Swap the parser like any other part (P2)
**Acceptance**
1. `parser` is slot 11. A setup without a parser line gets `raw_text`, the
   old behaviour, and keeps its old setup ID.
2. `parser: own_readers` gives a new setup ID, so runs with it are logged
   apart. A library reader (for example Docling) can be added later as a
   third part and compared on the same exam.

## 2. Requirements
- FR-001 File type comes from the first bytes, not the file name. The name
  only breaks ties between formats with no magic bytes.
- FR-002 One reader per file-type family, built on standard Python
  libraries; each reader fixes the quirks of its format (encodings, BOMs,
  title rows, duplicate keys, quoted-printable, EBCDIC, and so on).
- FR-003 A block has: kind, text (or fields), locator (file + line, page,
  sheet or turn), tags.
- FR-004 Tabular sources become table rows with `source_file` and
  `source_line`, values as written. They are not turned into text chunks.
- FR-005 PDFs are routed page by page: pages with a text layer go through
  pdfplumber; image-only pages go to the image reader.
- FR-006 Text from a file is data. Nothing a file says changes what the
  parser does (the vendor-quote injection trap GF51 stays a plain block).
- FR-007 The store is one SQLite file per parser setup; reports go to
  `results/parse/`.
- FR-008 Never ask for an API key in chat; the key lives in `.env` or the
  `ant auth login` profile on Bryan's Mac.

## 3. The 8 picks (Bryan's "Go with your picks", Dec 11)
1. Parser is an 11th swappable slot, set per setup.
2. Own readers, one per file-type family, standard Python libraries.
   Not Unstructured or Docling.
3. Every reader emits labeled blocks; tabular sources become rows.
4. File type from first bytes. PDFs routed per page.
5. Change detection: files table with path, SHA-256, reader, reader version,
   parsed_at.
6. Failures go to a coverage report; the run carries on.
7. Checks: sample tests per reader, count checks, garbage check, spot-check
   page, and the 52-fact check.
8. Image reader: Haiku vision, two fields (exact text + description), cached
   by hash, description labeled as machine-written; code check of IDs against
   structured records.

## 4. Out of scope
Chunking, embedding, the Postgres load, the ID crosswalk table and the
analytics views. They use the blocks and rows made here.
