"""Score OCR and the vision reader against the answer key, and list where they differ.

    python -m bench.image_readers.score  ->  results/scores.json

Terms
- CER (character error rate): edits needed to turn the reader's text into the key,
  divided by the key's length. 0.00 = perfect. Over 1.00 is possible when a reader
  adds a lot of wrong text.
- Spacing is ignored: runs of spaces become one space and blank lines are dropped,
  because column alignment on a receipt does not change what it says.
- "Numbers right": of the key's tokens that hold a digit (amounts, dates, codes),
  how many the reader wrote exactly.
- A disagreement is a digit token that one reader wrote and the other did not.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from rapidfuzz.distance import Levenshtein
from rapidfuzz import fuzz

HERE = Path(__file__).parent
R = HERE / "results"

KIND_NAMES = {"expenses": "Receipts", "fax_server": "Faxes", "photos": "Whiteboard photos",
              "scans": "Handwritten scans", "scanned_pdf": "Scanned PDFs"}
STRIKE = re.compile(r"\[crossed out:\s*([^\]]*)\]")
UNCLEAR = re.compile(r"\[unclear[^\]]*\]")
TOKEN = re.compile(r"[A-Za-z0-9$#*][A-Za-z0-9$#*\-/.:,%]*")


def norm(text: str) -> str:
    text = STRIKE.sub(r"\1", text)
    text = UNCLEAR.sub("", text).replace("\f", "\n")
    lines = (" ".join(l.split()) for l in text.splitlines())
    return "\n".join(l for l in lines if l)


def digit_tokens(text: str) -> list[str]:
    out = []
    for t in TOKEN.findall(norm(text)):
        t = t.strip(".,:;")
        if any(c.isdigit() for c in t):
            out.append(t)
    return out


def cer(hyp: str, ref: str) -> float:
    ref_n, hyp_n = norm(ref), norm(hyp)
    return Levenshtein.distance(hyp_n, ref_n) / max(1, len(ref_n))


def numbers_right(hyp: str, ref: str) -> tuple[int, int]:
    want, have = Counter(digit_tokens(ref)), Counter(digit_tokens(hyp))
    return sum(min(n, have[t]) for t, n in want.items()), sum(want.values())


def disagreements(ocr: str, vis: str, key: str) -> list[dict]:
    o, v, k = Counter(digit_tokens(ocr)), Counter(digit_tokens(vis)), Counter(digit_tokens(key))
    only_o = list((o - v).elements())
    only_v = list((v - o).elements())
    rows = []
    for t in only_o:                       # pair each OCR-only token with the closest vision-only token
        best = max(only_v, key=lambda u: fuzz.ratio(t, u), default=None)
        if best is not None and fuzz.ratio(t, best) >= 60:
            only_v.remove(best)
        else:
            best = None
        rows.append({"ocr": t, "vision": best})
    rows += [{"ocr": None, "vision": u} for u in only_v]
    for r in rows:
        r["ocr_in_key"] = r["ocr"] is not None and r["ocr"] in k
        r["vision_in_key"] = r["vision"] is not None and r["vision"] in k
        r["right"] = ("both" if r["ocr_in_key"] and r["vision_in_key"] else
                      "ocr" if r["ocr_in_key"] else "vision" if r["vision_in_key"] else "neither")
    return rows


def total(text: str) -> str | None:
    m = re.search(r"TOTAL\s*:?\s*\$?\s*([0-9][0-9.,]*)", norm(text), re.I)
    return m.group(1).rstrip(".,") if m else None


def traps(key, ocr, vis):
    fax = "fax_server/inbound/FAX_20200706_103315_TRICOPW.tif"
    wb = "photos/whiteboard/IMG_4471.jpg"
    rc = "expenses/receipts/receipt_20230302_0907_52.jpg"
    pdf = "legal_contracts/scanned/Calloway_MSA_2013_signed.pdf"

    def cutover(t):
        line = next((l for l in norm(t).splitlines() if "CUTOVER" in l.upper()), "")
        return line

    def has(rel, s):
        return {"ocr": s in norm(ocr[rel]["text"]), "vision": s in norm(vis[rel]["text"])}

    out = [
        {"id": "GF20-new-po", "file": fax, "test": "New PO TC-21-3581 read exactly", **has(fax, "TC-21-3581")},
        {"id": "GF20-old-po", "file": fax, "test": "Old PO PO465725 read with letter O (not zero)", **has(fax, "PO465725")},
        {"id": "GF21-strike", "file": wb, "test": "2/11 marked as crossed out",
         "ocr": False, "vision": "[crossed out: 2/11]" in vis[wb]["text"]},
        {"id": "GF21-actual", "file": wb, "test": "Cutover line shows 2/18",
         "ocr": "2/18" in cutover(ocr[wb]["text"]), "vision": "2/18" in cutover(vis[wb]["text"])},
        {"id": "receipt-44.26", "file": rc, "test": "TOTAL 44.26 copied as printed (items add to 44.25)",
         "ocr": total(ocr[rc]["text"]) == "44.26", "vision": total(vis[rc]["text"]) == "44.26"},
    ]
    for s in ["38%", "$27.90", "150 active seats"]:
        out.append({"id": f"GF02-{s}", "file": pdf, "test": f"Calloway discount clause shows {s}", **has(pdf, s)})
    receipts = [r for r in key if r.startswith("expenses/")]
    got = {who: sum(total(src[r]["text"]) == total(key[r]["text"]) for r in receipts) for who, src in (("ocr", ocr), ("vision", vis))}
    out.append({"id": "receipt-totals", "file": "all receipts", "test": f"Receipt TOTAL copied exactly (of {len(receipts)})",
                "ocr": got["ocr"], "vision": got["vision"], "out_of": len(receipts)})
    return out


def main():
    key = json.loads((R / "answer_key.json").read_text())
    ocr = json.loads((R / "ocr.json").read_text())
    vis = json.loads((R / "vision_standin.json").read_text())
    files = {}
    for rel, k in key.items():
        o, v = ocr[rel]["text"], vis[rel]["text"]
        no, nt = numbers_right(o, k["text"])
        nv, _ = numbers_right(v, k["text"])
        files[rel] = {
            "kind": KIND_NAMES[k["kind"]],
            "pages": len(ocr[rel]["pages"]),
            "cer_ocr": round(cer(o, k["text"]), 4),
            "cer_vision": round(cer(v, k["text"]), 4),
            "numbers_total": nt, "numbers_ocr": no, "numbers_vision": nv,
            "ocr_seconds": ocr[rel]["seconds"],
            "disagreements": disagreements(o, v, k["text"]),
        }
    by_kind = {}
    for rel, f in files.items():
        b = by_kind.setdefault(f["kind"], {"files": 0, "pages": 0, "key_chars": 0, "edits_ocr": 0, "edits_vision": 0,
                                           "numbers_total": 0, "numbers_ocr": 0, "numbers_vision": 0,
                                           "disagreements": 0, "ocr_seconds": 0.0})
        kl = len(norm(key[rel]["text"]))
        b["files"] += 1; b["pages"] += f["pages"]; b["key_chars"] += kl
        b["edits_ocr"] += round(f["cer_ocr"] * kl); b["edits_vision"] += round(f["cer_vision"] * kl)
        for x in ("numbers_total", "numbers_ocr", "numbers_vision"):
            b[x] += f[x]
        b["disagreements"] += len(f["disagreements"]); b["ocr_seconds"] += f["ocr_seconds"]
    tot = {x: sum(b[x] for b in by_kind.values()) for x in next(iter(by_kind.values()))}
    for b in [*by_kind.values(), tot]:
        b["cer_ocr"] = round(b["edits_ocr"] / b["key_chars"], 4)
        b["cer_vision"] = round(b["edits_vision"] / b["key_chars"], 4)
        b["ocr_seconds"] = round(b["ocr_seconds"], 1)
    right = Counter(r["right"] for f in files.values() for r in f["disagreements"])
    out = {"files": files, "by_kind": by_kind, "total": tot, "traps": traps(key, ocr, vis),
           "disagreement_right": dict(right)}
    (R / "scores.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"{'type':20} {'files':>5} {'CER ocr':>8} {'CER vis':>8} {'nums ocr':>9} {'nums vis':>9} {'disagree':>8}")
    for name, b in [*by_kind.items(), ("ALL", tot)]:
        print(f"{name:20} {b['files']:5} {b['cer_ocr']:8.3f} {b['cer_vision']:8.3f} "
              f"{b['numbers_ocr']:4}/{b['numbers_total']:<4} {b['numbers_vision']:4}/{b['numbers_total']:<4} {b['disagreements']:8}")
    print("who was right when they disagreed:", dict(right))
    for t in out["traps"]:
        print(f"{t['id']:22} ocr={t['ocr']!s:6} vision={t['vision']!s:6} {t['test']}")


if __name__ == "__main__":
    main()
