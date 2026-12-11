"""PowerPoint decks (.pptx), read from the zip with lxml (no python-pptx).

  * one "slide" block per slide in presentation order (locator "slide N"):
    the title first, then the text of every shape in shape order (groups
    opened up, tables rendered as rows).
  * speaker notes: a "notes" block per slide that has them.
  * tables on slides become Tables ("slide N table K", lines "row N").
  * hidden slides (<p:sld show="0">) are tagged "hidden-slide".
  * comments (ppt/comments/*.xml) become "comment" blocks."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile

from lxml import etree

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, kv_text, reader
from harness.parse.readers.office_common import grid_table, render_rows, table_blocks

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, recover=True)


def _xml(z, name):
    try:
        return etree.fromstring(z.read(name), _PARSER)
    except (KeyError, etree.XMLSyntaxError):
        return None


def _rels(z, part: str) -> dict[str, tuple[str, str]]:
    """{rId: (type suffix, absolute target)} for one part."""
    d, f = posixpath.split(part)
    root = _xml(z, posixpath.join(d, "_rels", f + ".rels"))
    out = {}
    if root is None:
        return out
    for r in root.findall(f"{{{PKG}}}Relationship"):
        tgt = r.get("Target") or ""
        if r.get("TargetMode") == "External":
            continue
        full = posixpath.normpath(posixpath.join(d, tgt)) if not tgt.startswith("/") else tgt.lstrip("/")
        out[r.get("Id")] = ((r.get("Type") or "").rsplit("/", 1)[-1], full)
    return out


def para_text(p) -> str:
    parts = []
    for el in p.iter():
        if not isinstance(el.tag, str):
            continue
        ln = etree.QName(el).localname
        if ln == "t" and etree.QName(el).namespace == A:
            parts.append(el.text or "")
        elif ln == "br":
            parts.append("\n")
        elif ln == "tab":
            parts.append("\t")
    return "".join(parts)


def body_text(tx) -> str:
    if tx is None:
        return ""
    lines = [para_text(p) for p in tx.findall(f"{{{A}}}p")]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip("\n")


def _ph_type(sp) -> str | None:
    ph = sp.find(f".//{{{P}}}nvPr/{{{P}}}ph")
    if ph is None:
        return None
    return ph.get("type") or "body"


def table_rows(tbl) -> list[list[str]]:
    rows = []
    for tr in tbl.findall(f"{{{A}}}tr"):
        row = []
        for tc in tr.findall(f"{{{A}}}tc"):
            if tc.get("hMerge") == "1" or tc.get("vMerge") == "1":
                row.append("")
                continue
            row.append(body_text(tc.find(f"{{{A}}}txBody")).strip())
        rows.append(row)
    return rows


def walk_shapes(tree):
    """Yield ("text", ph_type, text) and ("table", None, rows) in shape order."""
    for el in tree:
        if not isinstance(el.tag, str):
            continue
        ln = etree.QName(el).localname
        if ln == "sp":
            t = body_text(el.find(f"{{{P}}}txBody"))
            if t.strip():
                yield "text", _ph_type(el), t
        elif ln == "grpSp":
            yield from walk_shapes(el)
        elif ln == "graphicFrame":
            tbl = el.find(f".//{{{A}}}tbl")
            if tbl is not None:
                yield "table", None, table_rows(tbl)
        elif ln == "AlternateContent":
            ch = el.find("{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice")
            if ch is None:
                ch = el.find("{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback")
            if ch is not None:
                yield from walk_shapes(ch)


@reader
class PptxReader(Reader):
    name = "pptx"
    version = 1
    types = ("pptx",)
    family = "office"

    def read(self, data, path, ctx):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise ReadError(f"not a readable pptx zip: {e}")
        pres = _xml(z, "ppt/presentation.xml")
        if pres is None:
            raise ReadError("ppt/presentation.xml is missing or not XML")
        rels = _rels(z, "ppt/presentation.xml")
        order = []
        lst = pres.find(f"{{{P}}}sldIdLst")
        if lst is not None:
            for s in lst.findall(f"{{{P}}}sldId"):
                rid = s.get(f"{{{R}}}id")
                if rid in rels:
                    order.append(rels[rid][1])
        if not order:      # no list: fall back to file names
            order = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                           key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        out = Parsed()
        hidden_n = 0
        for no, part in enumerate(order, 1):
            sld = _xml(z, part)
            if sld is None:
                out.notes.append(f"slide {no}: {part} missing or not XML")
                continue
            hidden = (sld.get("show") or "1") in ("0", "false")
            tags = ["hidden-slide"] if hidden else []
            hidden_n += hidden
            tree = sld.find(f"{{{P}}}cSld/{{{P}}}spTree")
            title, lines, tk = None, [], 0
            for kind, ph, val in (walk_shapes(tree) if tree is not None else []):
                if kind == "text":
                    if ph in ("title", "ctrTitle") and title is None:
                        title = val
                    elif ph in ("sldNum", "dt", "ftr"):
                        continue
                    else:
                        lines.append(val)
                else:
                    tk += 1
                    rows = [r for r in val if any(c for c in r)]
                    if not rows:
                        continue
                    t = grid_table(f"slide {no} table {tk}", rows, tags=list(tags))
                    out.tables.append(t)
                    out.blocks.extend(table_blocks(t, f"slide {no} table {tk}", tags=list(tags)))
                    lines.append("\n".join(render_rows(t.columns, t.rows)))
            text = "\n".join(([title] if title else []) + lines)
            out.blocks.append(Block("slide", text, f"slide {no}",
                                    fields={"slide": no, "title": title, "hidden": hidden}, tags=list(tags)))
            srels = _rels(z, part)
            for typ, tgt in srels.values():
                if typ == "notesSlide":
                    ns = _xml(z, tgt)
                    if ns is None:
                        continue
                    nt = [val for kind, ph, val in walk_shapes(ns.find(f"{{{P}}}cSld/{{{P}}}spTree"))
                          if kind == "text" and ph in ("body", None)]
                    note = "\n".join(nt).strip()
                    if note:
                        out.blocks.append(Block("notes", note, f"slide {no} notes",
                                                fields={"slide": no, "title": title}, tags=list(tags)))
                elif typ == "comments":
                    cm = _xml(z, tgt)
                    if cm is None:
                        continue
                    for k, c in enumerate(cm.iter(f"{{{P}}}cm"), 1):
                        t = c.find(f"{{{P}}}text")
                        if t is not None and (t.text or "").strip():
                            out.blocks.append(Block("comment", t.text.strip(), f"slide {no} comment {k}",
                                                    fields={"slide": no, "author_id": c.get("authorId"),
                                                            "date": c.get("dt")}, tags=["comment"]))
        if hidden_n:
            out.notes.append(f"{hidden_n} hidden slides")
        props = {}
        core = _xml(z, "docProps/core.xml")
        if core is not None:
            for el in core:
                if isinstance(el.tag, str) and (el.text or "").strip():
                    props[etree.QName(el).localname] = el.text.strip()
        if props:
            out.blocks.append(Block("properties", kv_text(props), "document properties", fields=props))
        if not order:
            out.notes.append("presentation has no slides")
        return out
