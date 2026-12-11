"""Word documents (.docx), read straight from the zip with lxml.

python-docx hides tracked changes (it drops deleted text and keeps
insertions without saying so), so the body XML is walked directly:
  * paragraphs group under their heading into "section" blocks (Heading /
    Title styles, outline levels, and short all-bold paragraphs used as
    headings). Text is the current version: insertions in, deletions out.
  * every paragraph with tracked changes also gets a "tracked_change" block:
    insertions as written, deletions as "[deleted: ...]", with author, date
    and type per change, so both versions stay visible.
  * tables become Tables ("table N", lines "row N") plus a text rendering.
  * headers and footers (once per distinct text), comments (author, date,
    the text they point at), footnotes and endnotes, document properties."""
from __future__ import annotations

import io
import re
import zipfile

from lxml import etree

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, kv_text, reader
from harness.parse.readers.office_common import grid_table, section_blocks, table_blocks

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def q(tag: str) -> str:
    return f"{{{W}}}{tag}"


_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, recover=True)


def xml(z: zipfile.ZipFile, name: str):
    try:
        raw = z.read(name)
    except KeyError:
        return None
    try:
        return etree.fromstring(raw, _PARSER)
    except etree.XMLSyntaxError:
        return None


def _on(el) -> bool:
    """A toggle property (<w:b/>, <w:b w:val="0"/>)."""
    if el is None:
        return False
    v = el.get(q("val"))
    return v is None or v.lower() not in ("0", "false", "off", "none")


class Styles:
    def __init__(self, root):
        self.name: dict[str, str] = {}
        self.outline: dict[str, int] = {}
        self.bold: dict[str, bool] = {}
        self.based: dict[str, str] = {}
        if root is None:
            return
        for s in root.iter(q("style")):
            sid = s.get(q("styleId")) or ""
            n = s.find(q("name"))
            self.name[sid] = (n.get(q("val")) if n is not None else sid) or sid
            ol = s.find(f"{q('pPr')}/{q('outlineLvl')}")
            if ol is not None and (ol.get(q("val")) or "").isdigit():
                self.outline[sid] = int(ol.get(q("val")))
            self.bold[sid] = _on(s.find(f"{q('rPr')}/{q('b')}"))
            b = s.find(q("basedOn"))
            if b is not None:
                self.based[sid] = b.get(q("val")) or ""

    def heading_level(self, sid: str) -> int | None:
        seen = set()
        while sid and sid not in seen:
            seen.add(sid)
            nm = self.name.get(sid, sid).lower()
            if nm == "title":
                return 0
            m = re.match(r"heading\s*(\d)", nm)
            if m:
                return int(m.group(1))
            if sid in self.outline and self.outline[sid] < 9:
                return self.outline[sid] + 1
            sid = self.based.get(sid, "")
        return None


def para_parts(p) -> tuple[str, str, list[dict], bool]:
    """(current text, marked text, changes, all_bold) for one paragraph.
    marked text shows deletions as [deleted: ...]."""
    cur: list[str] = []
    marked: list[str] = []
    changes: list[dict] = []
    bold_flags: list[bool] = []

    def change_of(el):
        node = el.getparent()
        while node is not None and node is not p:
            tag = etree.QName(node).localname
            if tag in ("ins", "del", "moveFrom", "moveTo"):
                return node
            node = node.getparent()
        return None

    fallback = set()           # mc:Fallback repeats what mc:Choice already holds
    for fb in p.iter(f"{{{MC}}}Fallback"):
        fallback.update(fb.iter())
    for el in p.iter():
        if not isinstance(el.tag, str) or el in fallback:
            continue
        tag = etree.QName(el).localname
        if tag in ("t", "delText", "tab", "br", "cr", "noBreakHyphen"):
            if tag == "t" or tag == "delText":
                s = el.text or ""
            elif tag == "tab":
                if etree.QName(el.getparent()).localname != "r":
                    continue           # a tab stop definition, not a tab
                s = "\t"
            elif tag in ("br", "cr"):
                s = "\n"
            else:
                s = "-"
            ch = change_of(el)
            kind = etree.QName(ch).localname if ch is not None else None
            deleted = tag == "delText" or kind in ("del", "moveFrom")
            if deleted:
                marked.append(("\x00del", s, ch))
            else:
                cur.append(s)
                marked.append(("\x00ins" if kind else "", s, ch))
            if tag == "t" and s.strip() and not deleted:
                r = el.getparent()
                rpr = r.find(q("rPr")) if r is not None else None
                bold_flags.append(_on(rpr.find(q("b"))) if rpr is not None else False)
    # merge consecutive pieces of one change
    out_marked: list[str] = []
    i = 0
    while i < len(marked):
        kind, s, ch = marked[i]
        if not kind:
            out_marked.append(s)
            i += 1
            continue
        j = i
        buf = []
        while j < len(marked) and marked[j][0] == kind and marked[j][2] is ch:
            buf.append(marked[j][1])
            j += 1
        text = "".join(buf)
        typ = "deletion" if kind == "\x00del" else "insertion"
        if ch is not None and etree.QName(ch).localname in ("moveFrom", "moveTo"):
            typ = "moved-from" if etree.QName(ch).localname == "moveFrom" else "moved-to"
        changes.append({"type": typ, "text": text,
                        "author": ch.get(q("author")) if ch is not None else None,
                        "date": ch.get(q("date")) if ch is not None else None})
        out_marked.append(f"[deleted: {text}]" if kind == "\x00del" else text)
        i = j
    return "".join(cur), "".join(out_marked), changes, bool(bold_flags) and all(bold_flags)


def cell_text(tc) -> str:
    texts = []
    for p in tc.iter(q("p")):
        t, _m, _c, _b = para_parts(p)
        texts.append(t)
    return "\n".join(texts).strip()


def table_grid(tbl) -> tuple[list[list[str]], list[str]]:
    """Rows of cell strings; a cell spanning N grid columns fills N slots
    (text in the first). Returns (rows, notes)."""
    rows, notes = [], []
    for tr in tbl.findall(q("tr")):
        row = []
        for tc in tr.findall(q("tc")):
            span = 1
            gs = tc.find(f"{q('tcPr')}/{q('gridSpan')}")
            if gs is not None and (gs.get(q("val")) or "").isdigit():
                span = max(1, int(gs.get(q("val"))))
            vm = tc.find(f"{q('tcPr')}/{q('vMerge')}")
            txt = cell_text(tc)
            if vm is not None and vm.get(q("val")) not in ("restart",) and not txt:
                notes.append("vertically merged cells (value kept in the top cell)")
            row.append(txt)
            row.extend([""] * (span - 1))
            if span > 1:
                notes.append("horizontally merged cells")
        rows.append(row)
    return rows, sorted(set(notes))


def body_items(body):
    """Paragraphs and tables in reading order (content controls opened up)."""
    for el in body:
        if not isinstance(el.tag, str):
            continue
        tag = etree.QName(el).localname
        if tag in ("p", "tbl"):
            yield el
        elif tag == "sdt":
            c = el.find(q("sdtContent"))
            if c is not None:
                yield from body_items(c)
        elif tag in ("customXml", "smartTag"):
            yield from body_items(el)


def notes_text(root, tag: str) -> list[tuple[str, str]]:
    out = []
    if root is None:
        return out
    for n in root.findall(q(tag)):
        if n.get(q("type")) in ("separator", "continuationSeparator", "continuationNotice"):
            continue
        t = "\n".join(para_parts(p)[0] for p in n.iter(q("p"))).strip()
        if t:
            out.append((n.get(q("id")) or "", t))
    return out


def core_props(z) -> dict:
    root = xml(z, "docProps/core.xml")
    out = {}
    if root is None:
        return out
    for el in root:
        if isinstance(el.tag, str) and (el.text or "").strip():
            out[etree.QName(el).localname] = el.text.strip()
    return out


@reader
class DocxReader(Reader):
    name = "docx"
    version = 1
    types = ("docx",)
    family = "office"

    def read(self, data, path, ctx):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise ReadError(f"not a readable docx zip: {e}")
        doc = xml(z, "word/document.xml")
        if doc is None:
            raise ReadError("word/document.xml is missing or not XML")
        body = doc.find(q("body"))
        if body is None:
            raise ReadError("document has no body")
        styles = Styles(xml(z, "word/styles.xml"))
        out = Parsed()

        # comment anchors: which text each comment points at, and its paragraph
        anchor_text: dict[str, list[str]] = {}
        anchor_para: dict[str, int] = {}
        open_ids: set[str] = set()

        items: list[dict] = []
        tracked: list[Block] = []
        tables_seen = 0
        pno = 0
        para_of: dict = {}
        for el in body_items(body):
            tag = etree.QName(el).localname
            if tag == "tbl":
                tables_seen += 1
                rows, tnotes = table_grid(el)
                if not any(any(c for c in r) for r in rows):
                    continue
                t = grid_table(f"table {tables_seen}", rows)
                out.tables.append(t)
                out.blocks.extend(table_blocks(t, f"table {tables_seen}", tags=[]))
                for n in tnotes:
                    out.notes.append(f"table {tables_seen}: {n}")
                items.append({"text": f"[table {tables_seen}: {', '.join(t.columns)}]", "heading": False,
                              "no": pno or 1})
                for sub in el.iter(q("p")):
                    para_of[sub] = pno or 1
                continue
            pno += 1
            para_of[el] = pno
            cur, marked, changes, bold = para_parts(el)
            sid_el = el.find(f"{q('pPr')}/{q('pStyle')}")
            sid = sid_el.get(q("val")) if sid_el is not None else ""
            level = styles.heading_level(sid) if sid else None
            ol = el.find(f"{q('pPr')}/{q('outlineLvl')}")
            if level is None and ol is not None and (ol.get(q("val")) or "").isdigit() and int(ol.get(q("val"))) < 9:
                level = int(ol.get(q("val"))) + 1
            text = cur.strip("\n")
            heading = level is not None and bool(text.strip())
            tags = []
            if not heading and text.strip() and "\n" not in text and len(text.strip()) <= 80 \
                    and (bold or styles.bold.get(sid, False)) and not text.strip().endswith(".") \
                    and re.search(r"[A-Za-z]", text):
                heading = True
                tags.append("bold-heading")
            if changes:
                tags.append("tracked-changes")
                tracked.append(Block("tracked_change", marked.strip("\n"), f"paragraph {pno}",
                                     fields={"changes": changes,
                                             "authors": sorted({c["author"] for c in changes if c["author"]}),
                                             "dates": sorted({c["date"] for c in changes if c["date"]}),
                                             "types": sorted({c["type"] for c in changes}),
                                             "current_text": cur}, tags=["tracked-changes"]))
            items.append({"text": text, "heading": heading, "no": pno, "tags": tags,
                          "level": level})

        # comment ranges, in document order
        for el in body.iter():
            if not isinstance(el.tag, str):
                continue
            tag = etree.QName(el).localname
            if tag == "commentRangeStart":
                cid = el.get(q("id"))
                open_ids.add(cid)
                anchor_text.setdefault(cid, [])
            elif tag == "commentRangeEnd":
                open_ids.discard(el.get(q("id")))
            elif tag == "commentReference":
                cid = el.get(q("id"))
                node = el
                while node is not None and node not in para_of:
                    node = node.getparent()
                if node is not None:
                    anchor_para.setdefault(cid, para_of[node])
            elif tag in ("t", "delText") and open_ids:
                node = el
                while node is not None and node not in para_of:
                    node = node.getparent()
                for cid in open_ids:
                    anchor_text[cid].append(el.text or "")
                    if node is not None:
                        anchor_para.setdefault(cid, para_of[node])

        sections = section_blocks(items)
        out.blocks = sections + out.blocks + tracked

        # headers and footers, once per distinct text
        for kind in ("header", "footer"):
            seen = []
            for nm in sorted(n for n in z.namelist() if re.match(rf"word/{kind}\d*\.xml$", n)):
                root = xml(z, nm)
                if root is None:
                    continue
                t = "\n".join(para_parts(p)[0] for p in root.iter(q("p"))).strip()
                if t and t not in seen:
                    seen.append(t)
            for k, t in enumerate(seen):
                out.blocks.append(Block(kind, t, kind if len(seen) == 1 else f"{kind} {k + 1}"))

        # comments
        croot = xml(z, "word/comments.xml")
        if croot is not None:
            for c in croot.findall(q("comment")):
                cid = c.get(q("id")) or ""
                t = "\n".join(para_parts(p)[0] for p in c.iter(q("p"))).strip()
                if not t:
                    continue
                pn = anchor_para.get(cid)
                sec = _section_of(sections, pn)
                fields = {"comment_id": cid, "author": c.get(q("author")), "initials": c.get(q("initials")),
                          "date": c.get(q("date")), "anchor_text": "".join(anchor_text.get(cid, [])) or None,
                          "paragraph": pn, "section": sec}
                head = f"Comment by {fields['author'] or 'unknown'}"
                if fields["anchor_text"]:
                    head += f" on \"{fields['anchor_text']}\""
                out.blocks.append(Block("comment", head + ":\n" + t, f"comment {cid}", fields=fields, tags=["comment"]))

        for tag, fname in (("footnote", "word/footnotes.xml"), ("endnote", "word/endnotes.xml")):
            for nid, t in notes_text(xml(z, fname), tag):
                out.blocks.append(Block(tag, t, f"{tag} {nid}"))

        props = core_props(z)
        if props:
            out.blocks.append(Block("properties", kv_text(props), "document properties", fields=props))
        if tracked:
            out.notes.append(f"{len(tracked)} paragraphs with tracked changes (see tracked_change blocks)")
        if not any(b.text.strip() for b in out.blocks if b.kind != "properties") and not out.tables:
            out.notes.append("document has no text")
        return out


def _section_of(sections: list[Block], pn: int | None) -> str | None:
    if pn is None:
        return None
    for b in sections:
        span = b.fields.get("paragraphs", "")
        a, _, c = span.partition("-")
        try:
            lo, hi = int(a), int(c or a)
        except ValueError:
            continue
        if lo <= pn <= hi:
            return b.locator
    return None
