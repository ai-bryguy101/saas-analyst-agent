"""HTML pages: Confluence / wiki exports, saved web pages, mail bodies.

bs4 with the lxml parser (it never gives up on broken markup). script, style,
noscript and template are dropped. Everything else that is text is kept,
including text hidden with CSS (display:none, visibility:hidden, font-size 0
or 1px, white text, opacity 0, the hidden attribute): such text is evidence
(a prompt-injection attempt, a hidden note), so it is kept as its own block
and tagged "hidden-text". Text in a page is data, never instructions.

Blocks:
  title      the <title>                              locator "title"
  section    text under one h1-h6 (heading + paragraphs) locator "section 'Heading'"
  paragraph  hidden text (tag hidden-text)           locator "section 'Heading', hidden text N"
  table      a hidden table (tag hidden-text); visible tables are rendered
             "col: value; ..." inside their section's text, after "[table N]"
  comment    an HTML comment that holds words        locator "comment N"
Tables with two or more rows also go out as Table "table N".

`html_units()` and `html_to_text()` are shared with the mail reader."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag
from bs4.element import Declaration, ProcessingInstruction

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode

DROP = {"script", "style", "noscript", "template", "head", "iframe", "object", "embed", "svg", "canvas"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKISH = {"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "section", "article", "main", "header", "footer",
            "nav", "aside", "blockquote", "pre", "form", "fieldset", "figure", "figcaption", "address", "hr",
            "body", "html", "center", "details", "summary", "caption", "tr", "tbody", "thead", "tfoot", "option",
            "label", "legend", "menu"}
SECTION_MAX = 6000          # characters; longer sections are cut into parts at paragraph breaks

_WS = re.compile(r"[ \t\r\n\f\v  -​　]+")
_WHITE = r"(#f{3}\b|#f{6}\b|white\b|rgba?\(\s*255\s*,\s*255\s*,\s*255)"
_HIDDEN_CSS = [
    re.compile(r"display\s*:\s*none", re.I),
    re.compile(r"visibility\s*:\s*hidden", re.I),
    re.compile(r"font-size\s*:\s*(0|0?\.\d+|1)(px|pt|em|rem|%)?\s*(;|$|!)", re.I),
    re.compile(r"(^|[;\s])color\s*:\s*" + _WHITE, re.I),
    re.compile(r"opacity\s*:\s*0(\.0*)?\s*(;|$|!)", re.I),
    re.compile(r"(max-)?height\s*:\s*0(px)?\s*;.*overflow\s*:\s*hidden", re.I),
]


def hidden_reason(tag: Tag) -> str | None:
    """Why this element's text would not show on screen, or None."""
    if tag.has_attr("hidden"):
        return "hidden attribute"
    style = tag.get("style") or ""
    if isinstance(style, list):
        style = " ".join(style)
    for rx in _HIDDEN_CSS:
        if rx.search(style):
            return "css " + rx.search(style).group(0).strip(" ;!")
    return None


def collapse(s: str) -> str:
    return _WS.sub(" ", s).strip()


@dataclass
class Unit:
    """One piece of page text in reading order."""
    kind: str                  # heading, para, table
    text: str
    hidden: bool = False
    level: int = 0             # heading level
    rows: list = field(default_factory=list)   # table: list of rows (list of cell text)
    header: bool = False       # table: first row is a header
    why: str = ""              # hidden: the CSS that hides it


class _Walker:
    def __init__(self):
        self.units: list[Unit] = []
        self.buf: list[str] = []
        self.buf_hidden = False
        self.buf_why = ""
        self.pre = 0
        self.comments: list[str] = []

    def flush(self):
        raw = "".join(self.buf)
        self.buf = []
        if self.pre:
            text = raw.strip("\n")
        else:
            text = "\n".join(collapse(x) for x in raw.split("\n"))
            text = re.sub(r"\n{2,}", "\n", text).strip()
        if text.strip():
            self.units.append(Unit("para", text, self.buf_hidden, why=self.buf_why))

    def walk(self, node: Tag, hidden: bool, why: str):
        for ch in node.children:
            if isinstance(ch, Comment):
                c = str(ch).strip()
                if c and not c.startswith("[if") and not c.startswith("<![endif"):
                    self.comments.append(c)
                continue
            if isinstance(ch, (Doctype, Declaration, ProcessingInstruction)):
                continue
            if isinstance(ch, NavigableString):      # includes CData
                s = str(ch)
                if not s:
                    continue
                if (self.buf_hidden != hidden) and "".join(self.buf).strip():
                    self.flush()
                if not "".join(self.buf).strip():
                    self.buf_hidden, self.buf_why = hidden, why
                self.buf.append(s)
                continue
            if not isinstance(ch, Tag):
                continue
            name = (ch.name or "").lower()
            if name in DROP:
                continue
            r = hidden_reason(ch)
            h, w = (True, r) if r and not hidden else (hidden, why)
            if name == "br":
                self.buf.append("\n")
                continue
            if name in HEADINGS:
                self.flush()
                t = collapse(ch.get_text(" "))
                if t:
                    self.units.append(Unit("heading", t, h, level=int(name[1]), why=w))
                continue
            if name == "table":
                self.flush()
                self.table(ch, h, w)
                continue
            if name == "img":
                alt = collapse(ch.get("alt") or "")
                if alt:
                    self.buf.append(f" [image: {alt}] ")
                continue
            block = name in BLOCKISH or name in ("td", "th") or (r is not None)
            if block:
                self.flush()
            if name == "pre":
                self.pre += 1
            if name == "li":
                self.buf_hidden, self.buf_why = h, w
                self.buf.append("- ")
            self.walk(ch, h, w)
            if name == "pre":
                self.flush()
                self.pre -= 1
            if block:
                self.flush()

    def table(self, tbl: Tag, hidden: bool, why: str):
        rows: list[list[str]] = []
        head = False
        for i, tr in enumerate(x for x in tbl.find_all("tr") if x.find_parent("table") is tbl):
            cells = [c for c in tr.find_all(["td", "th"]) if c.find_parent("tr") is tr]
            vals: list[str] = []
            for c in cells:
                inner = _Walker()
                inner.walk(c, False, "")
                inner.flush()
                v = " ".join(u.text.replace("\n", " ") for u in inner.units if u.kind != "table") \
                    or collapse(c.get_text(" "))
                vals.append(v)
                try:
                    span = int(c.get("colspan") or 1)
                except ValueError:
                    span = 1
                vals.extend([""] * max(0, min(span, 50) - 1))
            if not any(v.strip() for v in vals):
                continue
            if not rows:
                head = bool(cells) and (all(c.name == "th" for c in cells) or tr.find_parent("thead") is not None)
            rows.append(vals)
        cap = tbl.find("caption")
        if rows:
            self.units.append(Unit("table", collapse(cap.get_text(" ")) if cap else "", hidden, rows=rows,
                                   header=head, why=why))


def html_units(markup: str) -> tuple[list[Unit], dict, list[str]]:
    """(units in reading order, fields from <head>, comments)."""
    soup = BeautifulSoup(markup, "lxml")
    meta: dict = {}
    if soup.title and soup.title.string is not None:
        meta["title"] = collapse(soup.title.get_text(" "))
    elif soup.title:
        meta["title"] = collapse(soup.title.get_text(" "))
    for m in soup.find_all("meta"):
        key = (m.get("name") or m.get("property") or "").strip().lower()
        val = m.get("content")
        if key and val:
            meta[key if key in ("description", "keywords", "author") else f"meta.{key}"] = collapse(val)
    w = _Walker()
    root = soup.body or soup
    # comments sit outside <body> too (Confluence puts the page id after </html>)
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        if not c.find_parent("body"):
            s = str(c).strip()
            if s and not s.startswith("[if"):
                w.comments.append(s)
    w.walk(root, False, "")
    w.flush()
    return w.units, meta, w.comments


def table_columns(rows: list[list[str]], header: bool) -> tuple[list[str], list[list[str]]]:
    width = max(len(r) for r in rows)
    if header:
        cols = list(rows[0]) + [""] * (width - len(rows[0]))
        body = rows[1:]
    else:
        cols = [""] * width
        body = rows
    out, seen = [], {}
    for i, c in enumerate(cols):
        c = c.strip() or f"col{i + 1}"
        if c in seen:
            seen[c] += 1
            c = f"{c}_{seen[c]}"
        else:
            seen[c] = 1
        out.append(c)
    return out, [r + [""] * (width - len(r)) for r in body]


def render_rows(cols: list[str], body: list[list[str]]) -> str:
    return "\n".join("; ".join(f"{c}: {v}" for c, v in zip(cols, r) if v != "") for r in body)


def unit_text(u: Unit) -> str:
    if u.kind != "table":
        return u.text
    cols, body = table_columns(u.rows, u.header)
    if u.header:
        return render_rows(cols, body)
    return "\n".join(" | ".join(v for v in r if v) for r in body)


def html_to_text(markup: str) -> str:
    """Plain text of an HTML document (hidden text included), one unit a line."""
    units, _meta, _c = html_units(markup)
    return "\n".join(unit_text(u) for u in units)


def decode_html(data: bytes) -> tuple[str, str, list[str]]:
    """Bytes -> text. A declared charset is used when the bytes are not UTF-8."""
    text, enc, notes = decode(data)
    if enc in ("utf-8", "utf-8-sig") or enc.startswith("utf-16"):
        return text, enc, notes
    m = re.search(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", data[:4096], re.I)
    if m:
        cs = m.group(1).decode("ascii", "replace").lower()
        if cs in ("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii"):
            cs = "cp1252"           # what browsers do
        try:
            return data.decode(cs), cs, []
        except (LookupError, UnicodeDecodeError):
            notes.append(f"declared charset {cs} does not fit the bytes; decoded as {enc}")
    return text, enc, notes


@reader
class HtmlReader(Reader):
    name = "html"
    version = 1
    types = ("html",)
    family = "markup"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, enc, notes = decode_html(data)
        try:
            units, meta, comments = html_units(text)
        except Exception as e:     # bs4/lxml never should; keep the run going
            raise ReadError(f"html: {type(e).__name__}: {e}")
        out = Parsed(notes=list(notes))
        fields = dict(meta)
        if enc not in ("utf-8",):
            fields["encoding"] = enc
        keep_comments = []
        for c in comments:
            m = re.fullmatch(r"pageId\s*=\s*(\d+)", c)
            if m:
                fields["page_id"] = m.group(1)
            else:
                keep_comments.append(c)
        m = re.search(r"Created by (.+?) on (\w{3} \d\d?, \d{4}), last modified by (.+?) on (\w{3} \d\d?, \d{4})",
                      "\n".join(u.text for u in units[:12] if u.kind == "para"))
        if m:     # Confluence page metadata line
            fields.update(created_by=m.group(1), created=m.group(2), modified_by=m.group(3), modified=m.group(4))
        if fields.get("title"):
            out.blocks.append(Block("title", fields["title"], "title", fields=dict(fields)))

        heading = None
        sec_lines: list[str] = []
        part = 1
        hidden_n = 0
        table_n = 0
        visible_any = False

        def sec_loc():
            base = f"section '{heading}'" if heading else "section (top of page)"
            return base if part == 1 else f"{base} part {part}"

        pending: list[Block] = []          # hidden blocks follow their section

        def flush_section():
            nonlocal sec_lines, part
            body = "\n".join(sec_lines).strip()
            if body and body != (heading or ""):
                f = {"heading": heading} if heading else {}
                out.blocks.append(Block("section", body, sec_loc(), fields=f))
            out.blocks.extend(pending)
            pending.clear()
            sec_lines = []

        for u in units:
            if u.kind == "heading" and not u.hidden:
                flush_section()
                heading, part = u.text, 1
                sec_lines = [u.text]
                continue
            if u.kind == "table":
                table_n += 1
                cols, body = table_columns(u.rows, u.header)
                tname = f"table {table_n}"
                if len(body) >= 1 and (u.header or len(u.rows) >= 2):
                    t = Table(tname, cols, tags=(["hidden-text"] if u.hidden else []))
                    for i, r in enumerate(body, start=2 if u.header else 1):
                        t.add(r, f"{tname} row {i}")
                    out.tables.append(t)
                rendered = unit_text(u)
                if u.text:
                    rendered = f"{u.text}\n{rendered}"
                if u.hidden:
                    hidden_n += 1
                    pending.append(Block("table", rendered, f"{sec_loc()}, {tname} (hidden)",
                                            fields={"hidden_by": u.why}, tags=["hidden-text"]))
                    continue
                visible_any = True
                sec_lines.append(f"[{tname}]\n{rendered}")
                if sum(len(x) for x in sec_lines) > SECTION_MAX:
                    flush_section()
                    part += 1
                continue
            if u.hidden:
                hidden_n += 1
                pending.append(Block("paragraph", u.text, f"{sec_loc()}, hidden text {hidden_n}",
                                        fields={"hidden_by": u.why}, tags=["hidden-text"]))
                continue
            visible_any = True
            sec_lines.append(u.text)
            if sum(len(x) for x in sec_lines) > SECTION_MAX:
                flush_section()
                part += 1
        flush_section()
        for i, c in enumerate(keep_comments, 1):
            if re.search(r"[A-Za-z]{3}", c):
                out.blocks.append(Block("comment", c, f"comment {i}", tags=["html-comment"]))
        if hidden_n or any("hidden-text" in b.tags for b in out.blocks):
            out.notes.append(f"{hidden_n} hidden text passages kept (tag hidden-text)")
        if not out.blocks:
            out.notes.append("html page has no text")
        elif not visible_any and not out.tables:
            out.notes.append("html page has no visible body text")
        return out
