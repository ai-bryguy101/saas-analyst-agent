"""Rebuild the true text of every image and scanned PDF from the generator.

The generator draws each image from known text. We rebuild the world with the
same seed, then re-run the two image modules with the drawing calls wrapped,
so every text string is recorded before it becomes pixels. Images go to a temp
folder; we compare their bytes with data/raw to prove the key matches.

    python -m bench.image_readers.answer_key  ->  bench/image_readers/results/answer_key.json
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import ImageDraw

from generator.sources import documents, imaging
from generator.world import build_world

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = Path(__file__).resolve().parent / "results" / "answer_key.json"
STRIKES = {"photos/whiteboard/IMG_4471.jpg": "2/11"}     # the one struck-through value the generator draws


def main(seed: int = 42):
    world = build_world(seed, 1.0)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "integrations").symlink_to(RAW / "integrations")      # imaging reads the old PO from the EDI files
    buf, quiet, key = [], [0], {}

    orig_text = ImageDraw.ImageDraw.text

    def text(self, xy, t, *a, **k):
        if not quiet[0]:
            buf.append(str(t))
        return orig_text(self, xy, t, *a, **k)

    def wrap_lines(fn):
        def inner(r, img, x, y, t, *a, **k):          # handwriting: one call per line
            buf.append(t)
            quiet[0] += 1
            try:
                return fn(r, img, x, y, t, *a, **k)
            finally:
                quiet[0] -= 1
        return inner

    def wrap_fax(fn):
        def inner(r, header, pages):
            n = len(pages)
            buf.append("\n\n".join(header.replace("{p}", f"{i:03d}/{n:03d}") + "\n" + p.rstrip("\n") for i, p in enumerate(pages, 1)))
            buf.append("\f".join(str(i) for i in range(n)))     # page count marker, removed below
            quiet[0] += 1
            try:
                return fn(r, header, pages)
            finally:
                quiet[0] -= 1
        return inner

    def wrap_scan(fn):
        def inner(r, pages, when):
            buf.append("\n\f\n".join(p + "\nRECEIVED" for p in pages))
            quiet[0] += 1
            try:
                return fn(r, pages, when)
            finally:
                quiet[0] -= 1
        return inner

    def wrap_write(fn, base):
        def inner(path, data):
            rel = Path(path).relative_to(base).as_posix()
            if rel.endswith((".tif", ".jpg", ".png", ".pdf")) and buf:
                lines = [b for b in buf if not (b and set(b) <= set("0123456789\f"))]
                pages = 1
                for b in buf:
                    if b and set(b) <= set("0123456789\f"):
                        pages = b.count("\f") + 1
                key[rel] = {"text": "\n".join(lines), "pages": pages, "sha256_rebuilt": hashlib.sha256(data).hexdigest()}
            buf.clear()
            return fn(path, data)
        return inner

    ImageDraw.ImageDraw.text = text
    imaging.handwriting = wrap_lines(imaging.handwriting)
    imaging.fax_pages = wrap_fax(imaging.fax_pages)
    documents.scan_pages = wrap_scan(documents.scan_pages)
    imaging.write_bytes = wrap_write(imaging.write_bytes, tmp)
    documents.write_bytes = wrap_write(documents.write_bytes, tmp)
    try:
        imaging.render(world, tmp, seed)
        documents.render(world, tmp, seed)
    finally:
        ImageDraw.ImageDraw.text = orig_text

    rows = {}
    for rel, v in sorted(key.items()):
        if rel.startswith("legal_contracts/") and "/scanned/" not in rel:
            continue
        real = RAW / rel
        v["sha256_real"] = hashlib.sha256(real.read_bytes()).hexdigest() if real.exists() else None
        v["bytes_match"] = v["sha256_real"] == v["sha256_rebuilt"]
        plain = v["text"]
        v["strike"] = STRIKES.get(rel)
        v["marked"] = plain.replace(v["strike"], f"[crossed out: {v['strike']}]", 1) if v["strike"] else plain
        v["kind"] = rel.split("/")[0] if not rel.startswith("legal") else "scanned_pdf"
        rows[rel] = v
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rows, indent=1))
    ok = sum(v["bytes_match"] for v in rows.values())
    print(f"{len(rows)} files in key, {ok} rebuilt byte-for-byte identical to data/raw")


if __name__ == "__main__":
    main()
