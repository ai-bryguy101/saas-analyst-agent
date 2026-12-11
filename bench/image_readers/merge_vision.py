"""Merge the vision reader's per-page JSON into one file keyed by data file.

    python -m bench.image_readers.merge_vision <dir with batch_*.json>  ->  results/vision_standin.json

This run used a Claude stand-in, not Haiku: no ANTHROPIC_API_KEY was set.
Each page has two fields: exact_text (with [crossed out: ...] and [unclear] marks)
and description. Pages of one file are joined with a form feed, like ocr.json.
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def main(src: str):
    per_page = {}
    for f in sorted(glob.glob(str(Path(src) / "*.json"))):
        per_page.update(json.loads(Path(f).read_text()))
    pages = json.loads((HERE / "results" / "pages.json").read_text())
    out, missing = {}, []
    for rel, names in pages.items():
        got = [per_page.get(n) for n in names]
        if any(g is None for g in got):
            missing.append(rel)
            continue
        out[rel] = {
            "reader": "Claude stand-in (not Haiku)",
            "pages": [g["exact_text"] for g in got],
            "descriptions": [g["description"] for g in got],
            "text": "\n\f\n".join(g["exact_text"] for g in got),
        }
    (HERE / "results" / "vision_standin.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(len(out), "files merged;", len(missing), "missing", missing[:5])


if __name__ == "__main__":
    main(sys.argv[1])
