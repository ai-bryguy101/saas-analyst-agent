"""Diagram files (draw.io / diagrams.net) and OCR layout files (hOCR).

draw.io: each <diagram> holds an mxGraphModel either as XML or compressed
(base64 -> raw deflate -> URL-encoded XML, as older draw.io saved it).
Blocks: one overview per diagram, one per labelled shape, one per edge
("source -> target [label]").

hOCR: one block per paragraph (ocr_par), or per page when the OCR has no
paragraphs. Words are joined into lines; fields give the mean and minimum
word confidence (x_wconf) and the words below 80% in low_conf_words."""
from __future__ import annotations

import base64
import html
import re
import zlib
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode

# =============================================================================== draw.io


def inflate_diagram(body: str) -> str:
    """Compressed <diagram> text -> mxGraphModel XML."""
    raw = base64.b64decode(body.strip())
    for wbits in (-15, 15, 31):
        try:
            xml = zlib.decompress(raw, wbits)
            break
        except zlib.error:
            continue
    else:
        raise ValueError("diagram body does not inflate")
    return unquote(xml.decode("utf-8", "replace"))


def label_text(value: str) -> str:
    """draw.io labels are often HTML: <br> -> newline, tags dropped, entities decoded."""
    if not value:
        return ""
    v = re.sub(r"<br\s*/?>|</div>|</p>|</li>", "\n", value, flags=re.I)
    v = re.sub(r"<[^>]+>", "", v)
    v = html.unescape(v).replace("\xa0", " ")
    return "\n".join(ln.strip() for ln in v.splitlines() if ln.strip())


def _one_line(s: str) -> str:
    return " ".join(s.split())


def _cells(model: ET.Element) -> list[dict]:
    """mxCells, also those wrapped in <object>/<UserObject> (label and extra
    attributes on the wrapper)."""
    out = []
    root = model.find("root")
    if root is None:
        root = model
    for el in root:
        tag = el.tag.split("}")[-1]
        if tag == "mxCell":
            out.append({"id": el.get("id"), "value": el.get("value") or "", "vertex": el.get("vertex") == "1",
                        "edge": el.get("edge") == "1", "source": el.get("source"), "target": el.get("target"),
                        "parent": el.get("parent"), "style": el.get("style") or "", "props": {}})
        elif tag in ("object", "UserObject"):
            cell = el.find("mxCell")
            props = {k: v for k, v in el.attrib.items() if k not in ("id", "label", "placeholders")}
            c = cell if cell is not None else el
            out.append({"id": el.get("id"), "value": el.get("label") or "", "vertex": c.get("vertex") == "1",
                        "edge": c.get("edge") == "1", "source": c.get("source"), "target": c.get("target"),
                        "parent": c.get("parent"), "style": c.get("style") or "", "props": props})
    return out


@reader
class DrawioReader(Reader):
    name = "drawio"
    version = 1
    types = ("drawio",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, _enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        try:
            root = ET.fromstring(text.lstrip("﻿"))
        except ET.ParseError as e:
            raise ReadError(f"drawio: XML does not parse: {e}")
        diagrams = root.findall(".//diagram") if root.tag == "mxfile" else []
        if root.tag == "mxGraphModel":
            models = [("Diagram", None, root, False)]
        else:
            models = []
            for d in diagrams:
                name = d.get("name") or d.get("id") or "Diagram"
                model = d.find("mxGraphModel")
                compressed = False
                if model is None and (d.text or "").strip():
                    body = d.text.strip()
                    try:
                        xml = body if body.startswith("<") else inflate_diagram(body)
                        compressed = not body.startswith("<")
                        model = ET.fromstring(xml)
                    except Exception as e:
                        out.notes.append(f"diagram '{name}': cannot decode body: {type(e).__name__}: {e}")
                        continue
                if model is None:
                    out.notes.append(f"diagram '{name}' is empty")
                    continue
                models.append((name, d.get("id"), model, compressed))
        if not models:
            raise ReadError("drawio: no diagrams")
        meta = {k: root.get(k) for k in ("host", "modified", "agent", "version") if root.get(k)}
        for k, (name, did, model, compressed) in enumerate(models, 1):
            cells = _cells(model)
            labels = {c["id"]: label_text(c["value"]) for c in cells}
            nodes = [c for c in cells if c["vertex"]]
            edges = [c for c in cells if c["edge"]]
            pre = f"diagram {k} '{name}'"
            tags = ["diagram"] + (["decompressed"] if compressed else [])
            if compressed:
                out.notes.append(f"{pre}: body was compressed (base64 + deflate + URL-encoding), decoded")
            node_lines, edge_lines = [], []
            for c in nodes:
                lab = labels[c["id"]]
                if not lab and not c["props"]:
                    continue
                txt = _one_line(lab)
                if c["props"]:
                    txt += " (" + ", ".join(f"{a}={b}" for a, b in c["props"].items()) + ")"
                node_lines.append(f"- {txt}")
                out.blocks.append(Block("shape", lab or txt, f"{pre}, cell {c['id']}",
                                        fields={"diagram": name, "cell_id": c["id"], "label": lab, **c["props"]},
                                        tags=list(tags)))
            for c in edges:
                src = _one_line(labels.get(c["source"], "")) or c["source"] or "?"
                dst = _one_line(labels.get(c["target"], "")) or c["target"] or "?"
                lab = _one_line(labels[c["id"]])
                line = f"{src} -> {dst}" + (f" [{lab}]" if lab else "")
                edge_lines.append(f"- {line}")
                out.blocks.append(Block("edge", line, f"{pre}, cell {c['id']}",
                                        fields={"diagram": name, "cell_id": c["id"], "source": c["source"],
                                                "target": c["target"], "source_label": src, "target_label": dst,
                                                "label": lab}, tags=list(tags)))
            overview = [f"Diagram '{name}'" + (f" (file modified {meta['modified']})" if meta.get("modified") else "")
                        + (", stored compressed" if compressed else "")]
            if node_lines:
                overview += ["Shapes:"] + node_lines
            if edge_lines:
                overview += ["Connections:"] + edge_lines
            out.blocks.insert(len(out.blocks) - len(node_lines) - len(edge_lines),
                              Block("diagram", "\n".join(overview), pre,
                                    fields={"diagram": name, "diagram_id": did, "shapes": len(node_lines),
                                            "edges": len(edge_lines), "compressed": compressed, **meta},
                                    tags=list(tags)))
        return out


# =============================================================================== hOCR

LOW_CONF = 80


def _title_props(title: str) -> dict:
    out = {}
    for part in (title or "").split(";"):
        bits = part.strip().split()
        if bits:
            out[bits[0]] = bits[1:]
    return out


def _bbox(title: str):
    b = _title_props(title).get("bbox")
    try:
        return tuple(int(x) for x in b[:4]) if b else None
    except ValueError:
        return None


def _conf(title: str):
    c = _title_props(title).get("x_wconf")
    try:
        return float(c[0]) if c else None
    except ValueError:
        return None


def _classes(el) -> set:
    return set((el.get("class") or "").split())


def _words_in(el) -> list[dict]:
    out = []
    for w in el.iter():
        if "ocrx_word" in _classes(w):
            t = "".join(w.itertext()).strip()
            if t:
                c = _conf(w.get("title", ""))
                out.append({"text": t, "conf": int(c) if c is not None and c.is_integer() else c,
                            "bbox": _bbox(w.get("title", ""))})
    return out


def _lines_from(el, words: list[dict]) -> list[str]:
    """Text lines: ocr_line elements when present, else words grouped by height."""
    lines = [ln for ln in el.iter() if _classes(ln) & {"ocr_line", "ocrx_line", "ocr_header", "ocr_caption",
                                                       "ocr_textfloat"}]
    if lines:
        return [" ".join(w["text"] for w in _words_in(ln)) for ln in lines if _words_in(ln)]
    if words and all(w["bbox"] for w in words):
        rows: list[list[dict]] = []
        for w in sorted(words, key=lambda w: (w["bbox"][1], w["bbox"][0])):
            mid = (w["bbox"][1] + w["bbox"][3]) / 2
            h = max(1, w["bbox"][3] - w["bbox"][1])
            if rows:
                r = rows[-1][0]["bbox"]
                if abs(mid - (r[1] + r[3]) / 2) <= h / 2:
                    rows[-1].append(w)
                    continue
            rows.append([w])
        return [" ".join(w["text"] for w in sorted(r, key=lambda w: w["bbox"][0])) for r in rows]
    return [" ".join(w["text"] for w in words)] if words else []


def _conf_fields(words: list[dict]) -> dict:
    confs = [w["conf"] for w in words if w["conf"] is not None]
    f = {"word_count": len(words)}
    if confs:
        f["mean_conf"] = round(sum(confs) / len(confs), 1)
        f["min_conf"] = min(confs)
        f["low_conf_words"] = [{"word": w["text"], "conf": w["conf"]} for w in words
                               if w["conf"] is not None and w["conf"] < LOW_CONF]
    return f


@reader
class HocrReader(Reader):
    name = "hocr"
    version = 1
    types = ("hocr",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        import lxml.html
        text, _enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        body = re.sub(r"^\s*<\?xml[^>]*\?>", "", text.lstrip("﻿"))
        try:
            doc = lxml.html.fromstring(body)
        except Exception as e:
            raise ReadError(f"hocr: does not parse: {e}")
        system = doc.xpath("//meta[@name='ocr-system']/@content")
        pages = [el for el in doc.iter() if "ocr_page" in _classes(el)] or [doc]
        total_low = 0
        all_words = 0
        for pi, page in enumerate(pages, 1):
            props = _title_props(page.get("title", ""))
            pno = pi
            if props.get("ppageno"):
                try:
                    pno = int(props["ppageno"][0]) + 1
                except ValueError:
                    pass
            pars = [p for p in page.iter() if "ocr_par" in _classes(p)]
            units = [(f"page {pno}, paragraph {k}", p) for k, p in enumerate(pars, 1)] if pars else [(f"page {pno}", page)]
            for loc, el in units:
                words = _words_in(el)
                lines = _lines_from(el, words)
                if not lines and not words:
                    continue
                f = {"page": pno, **_conf_fields(words)}
                if system:
                    f["ocr_system"] = system[0]
                tags = ["machine-read", "ocr"]
                if f.get("low_conf_words"):
                    tags.append("low-confidence")
                    total_low += len(f["low_conf_words"])
                all_words += len(words)
                out.blocks.append(Block("page" if not pars else "paragraph", "\n".join(lines), loc, fields=f, tags=tags))
        if not out.blocks:
            raise ReadError("hocr: no words")
        out.notes.append(f"{all_words} OCR words, {total_low} below {LOW_CONF}% confidence")
        return out
