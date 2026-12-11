"""Turn every image and scanned PDF in the answer key into page PNGs (one per page)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageSequence

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"


def page_id(rel: str) -> str:
    return rel.replace("/", "__").rsplit(".", 1)[0]


def main(out_dir: str):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    key = json.loads((Path(__file__).parent / "results" / "answer_key.json").read_text())
    pages = {}
    for rel in key:
        src = RAW / rel
        pid = page_id(rel)
        if rel.endswith(".pdf"):
            subprocess.run(["pdfimages", "-png", str(src), str(out / pid)], check=True)   # the scan's own pixels, no resampling
            files = sorted(out.glob(pid + "-*.png"))
            names = []
            for i, f in enumerate(files, 1):
                dst = out / f"{pid}_p{i}.png"
                f.rename(dst)
                names.append(dst.name)
        else:
            names = []
            with Image.open(src) as im:
                for i, fr in enumerate(ImageSequence.Iterator(im), 1):
                    dst = out / f"{pid}_p{i}.png"
                    fr.convert("L" if rel.endswith(".tif") else "RGB").save(dst)
                    names.append(dst.name)
        pages[rel] = names
    (Path(__file__).parent / "results" / "pages.json").write_text(json.dumps(pages, indent=1))
    print(sum(len(v) for v in pages.values()), "pages from", len(pages), "files")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/pages")
