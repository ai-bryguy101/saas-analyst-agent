"""Run Tesseract OCR on every page PNG. Free, local, same output every run.

    python -m bench.image_readers.run_ocr /tmp/pages  ->  results/ocr.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent


def ocr(path: Path) -> tuple[str, float]:
    t = time.time()
    txt = subprocess.run(["tesseract", str(path), "-", "-l", "eng", "--psm", "3"], capture_output=True, text=True, check=True,
                         env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout   # one thread per page; 4 pages at once
    return txt, time.time() - t


def main(page_dir: str):
    pages = json.loads((HERE / "results" / "pages.json").read_text())
    jobs = [(rel, i, Path(page_dir) / n) for rel, names in pages.items() for i, n in enumerate(names)]
    with ThreadPoolExecutor(4) as ex:
        done = list(ex.map(lambda j: (j[0], j[1], *ocr(j[2])), jobs))
    out = {}
    for rel, i, txt, secs in done:
        o = out.setdefault(rel, {"pages": [], "seconds": 0.0})
        o["pages"].append(txt.rstrip())
        o["seconds"] += secs
    for o in out.values():
        o["text"] = "\n\f\n".join(o["pages"])
        o["seconds"] = round(o["seconds"], 2)
    (HERE / "results" / "ocr.json").write_text(json.dumps(out, indent=1))
    ver = subprocess.run(["tesseract", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    print(ver, len(out), "files,", round(sum(o["seconds"] for o in out.values()), 1), "s of OCR time")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/pages")
