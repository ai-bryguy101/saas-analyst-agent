"""Build data.json and small JPEG previews for the comparison page.

    python -m bench.image_readers.build_site_data /tmp/pages /tmp/site
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).parent
R = HERE / "results"


def main(page_dir: str, out: str):
    out = Path(out); (out / "img").mkdir(parents=True, exist_ok=True)
    key = json.loads((R / "answer_key.json").read_text())
    ocr = json.loads((R / "ocr.json").read_text())
    vis = json.loads((R / "vision_standin.json").read_text())
    sc = json.loads((R / "scores.json").read_text())
    pages = json.loads((R / "pages.json").read_text())
    rows = []
    for rel, names in pages.items():
        imgs = []
        for n in names:
            im = Image.open(Path(page_dir) / n)
            im = im.convert("L" if im.mode in ("1", "L") else "RGB")
            im.thumbnail((900, 1200))
            dst = n.replace(".png", ".jpg")
            im.save(out / "img" / dst, quality=68, optimize=True)
            imgs.append(dst)
        f = sc["files"][rel]
        rows.append({"rel": rel, "kind": f["kind"], "img": imgs, "key": key[rel]["marked"], "ocr": ocr[rel]["text"],
                     "vis": vis[rel]["text"], "desc": vis[rel]["descriptions"], "cer_o": f["cer_ocr"], "cer_v": f["cer_vision"],
                     "n_t": f["numbers_total"], "n_o": f["numbers_ocr"], "n_v": f["numbers_vision"], "dis": f["disagreements"]})
    (out / "data.json").write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")
    summary = {k: sc[k] for k in ("by_kind", "total", "traps", "disagreement_right")}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False))
    print(len(rows), "files")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
