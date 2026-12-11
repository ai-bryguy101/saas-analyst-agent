# Implementation Plan: Parsing (ingest step 1)

Spec: [spec.md](spec.md). Decision record: ADR-0019.

## Shape

```
data/raw/<file>
   │  first bytes ──► sniff.py ──► type (pdf, csv, tiff, ebcdic, ...)
   ▼
readers/<family>.py   (35 readers, picked by type; some also look at
   │                   neighbours, e.g. a COBOL copybook for EBCDIC)
   │  image pages ──► vision.py ──► Haiku (his key) or stand-in results
   ▼
Parsed = blocks [kind, text, locator, fields, tags] + tables [columns, rows, lines]
   ▼
store.py  ──► .harness/parse/own_readers-<vision>/parse.sqlite
   │           files · blocks · tables_index · t_<file>__<table> · code_checks
   ▼
run.py (SHA-256 change detection) ──► results/parse/coverage.csv, summary.json
checks.py ──► code check, 52-fact check, count checks ──► checks.json, factcheck.json
spotcheck.py ──► results/parse/spotcheck.html
```

## Files
| Path | What it does |
|---|---|
| `backend/harness/parse/model.py` | Block, Table, Parsed, ReadError |
| `backend/harness/parse/sniff.py` | type from magic bytes and content |
| `backend/harness/parse/textcodec.py` | decode (BOMs, UTF-16, cp1252 line by line), mojibake fix, garbage ratio |
| `backend/harness/parse/readers/` | one module per family; `base.py` has the registry and helpers |
| `backend/harness/parse/vision.py` | image reader: prompt, schema, Haiku client, stand-in client, cache, cost cap |
| `backend/harness/parse/engine.py` | parse_bytes: sniff, pick a reader, nested files (zip, gzip, mail attachments) |
| `backend/harness/parse/store.py` | SQLite parse store |
| `backend/harness/parse/run.py` | corpus run with change detection; coverage report |
| `backend/harness/parse/checks.py` | code check, fact check, count checks |
| `backend/harness/parse/spotcheck.py` | file-beside-blocks HTML page |
| `backend/parts/parser/readers.py` | slot 11 parts: `raw_text` (old) and `own_readers` |
| `data/exam/parse_evidence.yaml` | evidence strings per golden fact (153 entries) |
| `data/exam/vision_standin.json` | stand-in image results, labeled "Claude stand-in (not Haiku)" |

## Store choice
SQLite for step 1 (my pick): it runs on the Mac and in the cloud box with no
server, and one file per parser setup keeps setups apart. The table shapes
match what the Postgres load (ADR-0004) will create, so that step copies rows.

## Cost
Stand-in runs cost $0. A Haiku run reads 177 image pages (146 image files and
the image-only pages of 7 scanned PDFs). Estimate: about 1,600 input and 300
output tokens per page, under $0.10 in all. The cap stops calls at $2. Cached
pages cost nothing on the next run.

## Runs on a MacBook Air M5 (16 GB, no CUDA)
No GPU and no local model. A full stand-in run takes about 70 s here and
writes a 0.9 GB store; peak memory was about 0.5 GB.
