# Image readers: OCR vs vision model

Compares two ways to read text from the 153 image files in data/raw
(60 receipts, 47 faxes, 15 whiteboard photos, 24 handwritten scans, 7 scanned PDFs; 177 pages).

| Step | Command | Output |
|---|---|---|
| 1. Answer key from the generator (seed 42) | `python -m bench.image_readers.answer_key` | results/answer_key.json (153/153 files rebuilt byte-for-byte) |
| 2. Split files into page PNGs | `python -m bench.image_readers.pages /tmp/pages` | results/pages.json |
| 3. Tesseract OCR (5.3.4, `--psm 3`) | `python -m bench.image_readers.run_ocr /tmp/pages` | results/ocr.json |
| 4. Vision reader, per-page JSON merged | `python -m bench.image_readers.merge_vision <dir>` | results/vision_standin.json |
| 5. Score | `python -m bench.image_readers.score` | results/scores.json |
| 6. Page data | `python -m bench.image_readers.build_site_data /tmp/pages <out>` | data.json, summary.json, img/ for site/index.html |

**The vision results are a Claude stand-in, not Haiku.** No ANTHROPIC_API_KEY was set when this ran.
Haiku is a smaller model and may score lower. Rerun step 4 with Haiku before you rely on these numbers.

## Results (Dec 11, 2026)

| Type | Files | CER OCR | CER vision | Numbers right OCR | Numbers right vision |
|---|---|---|---|---|---|
| Receipts | 60 | 65.4% | 1.2% | 134/600 | 600/600 |
| Faxes | 47 | 9.7% | 0.0% | 277/436 | 435/436 |
| Scanned PDFs | 7 | 1.3% | 0.6% | 168/168 | 168/168 |
| Whiteboard photos | 15 | 1.7% | 0.0% | 26/27 | 27/27 |
| Handwritten scans | 24 | 1.1% | 0.0% | 34/34 | 34/34 |
| **All** | 153 | 21.5% | 0.5% | 639/1265 | 1264/1265 |

CER = character error rate, spacing ignored. Most vision edits are layout (shorter dash lines, skipped "RECEIVED" stamp).

Traps: both read GF20's TC-21-3581. Both wrote the old PO as P0465725 (zero); the fax prints PO465725 (letter O),
and in that font the two glyphs have the same pixels, so a code check against the EDI 850 must fix it.
Only the vision reader marked GF21's crossed-out 2/11. OCR dropped the TOTAL line on 59 of 60 receipts.
