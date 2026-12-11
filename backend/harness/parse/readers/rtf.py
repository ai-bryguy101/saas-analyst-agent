"""Rich Text Format (.rtf, and RTF saved as .doc) with a small own parser.

The parser walks groups and control words:
  * \\'hh bytes are decoded with the document code page (\\ansicpg, default
    cp1252; \\mac, \\pc, \\pca switch the default); \\uN? gives a Unicode
    character and skips the next \\ucN fallback characters.
  * destinations that are not body text are skipped: \\fonttbl, \\colortbl,
    \\stylesheet (style names are kept to spot headings), \\info (title,
    author, dates go to fields), pictures, objects, field instructions and
    every \\*\\... ignorable group.
  * \\par, \\line, \\sect, \\page -> new line; \\tab -> tab; \\cell -> tab;
    \\row -> new line; quotes and dashes become their characters.
Then paragraphs group under headings (heading styles, outline levels, short
all-bold paragraphs, short ALL-CAPS lines) into "section" blocks."""
from __future__ import annotations

import codecs
import re

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, kv_text, reader
from harness.parse.readers.office_common import section_blocks

SKIP_DEST = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "fldinst", "listtable",
    "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "themedata", "colorschememapping",
    "datastore", "latentstyles", "pgdsctbl", "filetbl", "revtbl", "bkmkstart", "bkmkend",
    "xe", "tc", "tcn", "objdata", "objclass", "objname", "result", "nonshppict", "shppict",
    "blipuid", "header", "headerl", "headerr", "headerf", "footer", "footerl", "footerr", "footerf",
    "footnote", "annotation", "atnid", "atnauthor", "atrfstart", "atrfend", "listtext", "pntext",
    "pntxta", "pntxtb", "falt", "panose", "fname", "template", "userprops", "docvar", "sp", "sn", "sv",
    "mmathPr", "wgrffmtfilter", "passwordhash", "ftnsep", "ftnsepc", "aftnsep", "aftnsepc", "operator",
    "printim", "revtim", "creatim", "buptim", "hlinkbase", "title", "subject", "author", "manager",
    "company", "category", "keywords", "comment", "doccomm", "nofpages", "nofwords", "nofchars", "id",
    "version", "vern", "edmins",
}
# body-level destinations kept aside rather than dropped
SIDE_DEST = {"header": "header", "headerl": "header", "headerr": "header", "headerf": "header",
             "footer": "footer", "footerl": "footer", "footerr": "footer", "footerf": "footer",
             "footnote": "footnote", "annotation": "comment"}
INFO_TEXT = {"title", "subject", "author", "manager", "company", "category", "keywords", "comment",
             "doccomm", "operator"}
INFO_TIME = {"creatim": "created", "revtim": "revised", "printim": "printed", "buptim": "backed_up"}
SPECIAL = {"emdash": "\u2014", "endash": "\u2013", "bullet": "\u2022", "lquote": "\u2018", "rquote": "\u2019",
           "ldblquote": "\u201c", "rdblquote": "\u201d", "emspace": "\u2003", "enspace": "\u2002",
           "qmspace": "\u2005", "zwj": "\u200d", "zwnj": "\u200c", "ltrmark": "", "rtlmark": ""}
CP_DEFAULT = {"ansi": "cp1252", "mac": "mac_roman", "pc": "cp437", "pca": "cp850"}

_TOKEN = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([\r\n]+)|([^\\{}\r\n]+)", re.S)


def _codec(cp: str) -> str:
    try:
        codecs.lookup(cp)
        return cp
    except LookupError:
        return "cp1252"


class _Para:
    __slots__ = ("text", "bold", "total", "style", "outline", "side")

    def __init__(self, side=None):
        self.text: list[str] = []
        self.bold = 0
        self.total = 0
        self.style = 0
        self.outline = None
        self.side = side


def parse_rtf(data: bytes) -> dict:
    """Returns {"paragraphs": [(text, all_bold, style, outline)], "info": {...},
    "styles": {n: name}, "side": {"header": [...], ...}, "codepage": cp, "notes": []}."""
    if not data.lstrip()[:5] == b"{\\rtf":
        raise ReadError("not RTF (no {\\rtf header)")
    cp = "cp1252"
    info: dict = {}
    styles: dict[int, str] = {}
    notes: list[str] = []
    side: dict[str, list[str]] = {}
    paras: list[tuple[str, bool, int, int | None]] = []

    # group state: dest (None = body), skip, uc, bold, side, info key, style capture
    st = {"dest": None, "skip": False, "uc": 1, "b": False, "side": None, "info": None, "sty": None}
    stack: list[dict] = []
    para = _Para()
    side_para: dict[str, _Para] = {}
    pending: bytearray = bytearray()      # \'hh bytes waiting to be decoded together
    skip_n = 0                            # fallback chars still to skip after \uN
    star = False                          # saw \* in this group
    info_buf: list[str] = []
    sty_buf: list[str] = []
    sty_num = [0]
    time_parts: dict = {}

    def target():
        if st["side"]:
            return side_para.setdefault(st["side"], _Para(st["side"]))
        return para

    def emit(s: str):
        if not s:
            return
        if st["info"] is not None:
            info_buf.append(s)
            return
        if st["sty"] is not None:
            sty_buf.append(s)
            return
        if st["skip"]:
            return
        p = target()
        p.text.append(s)
        n = sum(1 for c in s if not c.isspace())
        p.total += n
        if st["b"]:
            p.bold += n

    def flush_bytes():
        if pending:
            emit(bytes(pending).decode(_codec(cp), errors="replace"))
            pending.clear()

    def end_para():
        nonlocal para
        p = target()
        text = "".join(p.text)
        if st["side"]:
            if text.strip():
                side.setdefault(st["side"], []).append(text)
            side_para[st["side"]] = _Para(st["side"])
            return
        paras.append((text, p.total > 0 and p.bold == p.total, p.style, p.outline))
        nxt = _Para()
        nxt.style, nxt.outline = p.style, p.outline
        para = nxt

    pos = 0
    n = len(data)
    while pos < n:
        m = _TOKEN.match(data, pos)
        if not m:
            pos += 1
            continue
        pos = m.end()
        word, arg, hexb, sym, brace, nl, text = m.groups()
        if word is not None or sym is not None:
            if skip_n > 0 and not (sym in (b"{", b"}")):
                skip_n -= 1
                continue
        if hexb is not None:
            if skip_n > 0:
                skip_n -= 1
                continue
            if not st["skip"] or st["info"] is not None or st["sty"] is not None:
                pending.append(int(hexb, 16))
            continue
        if text is not None and skip_n > 0:
            k = min(skip_n, len(text))
            skip_n -= k
            text = text[k:]
            if not text:
                continue
        flush_bytes()
        if brace is not None:
            skip_n = 0
            if brace == b"{":
                stack.append(dict(st))
                star = False
            else:
                closing = st
                if closing["info"] is not None and (not stack or stack[-1]["info"] != closing["info"]):
                    key = closing["info"]
                    if key in INFO_TIME:
                        tp = time_parts.pop(key, {})
                        if "yr" in tp:
                            info[INFO_TIME[key]] = (f"{tp.get('yr', 0):04d}-{tp.get('mo', 1):02d}-{tp.get('dy', 1):02d}"
                                                    + (f" {tp.get('hr', 0):02d}:{tp.get('min', 0):02d}" if "hr" in tp else ""))
                    else:
                        val = "".join(info_buf).strip()
                        if val:
                            info[key] = val
                    info_buf.clear()
                if closing["sty"] is not None and (not stack or stack[-1]["sty"] is None or stack[-1]["sty"] != closing["sty"]):
                    name = "".join(sty_buf).strip().rstrip(";").strip()
                    if name:
                        styles[closing["sty"]] = name
                    sty_buf.clear()
                if closing["side"] and (not stack or stack[-1]["side"] != closing["side"]):
                    sp = side_para.pop(closing["side"], None)
                    if sp is not None and "".join(sp.text).strip():
                        side.setdefault(closing["side"], []).append("".join(sp.text))
                if stack:
                    st = stack.pop()
                star = False
            continue
        if nl is not None:
            continue
        if text is not None:
            emit(_decode_raw(text, cp))
            continue
        if sym is not None:
            c = sym.decode("latin-1")
            if c in "\\{}":
                emit(c)
            elif c == "~":
                emit("\u00a0")
            elif c == "_":
                emit("\u2011")
            elif c == "-":
                pass
            elif c == "*":
                star = True              # ignorable destination: skipped unless known below
                st["skip"] = True
                st["dest"] = st["dest"] or "*"
            elif c in "\r\n":
                if not st["skip"]:
                    end_para()
            elif c == ":":
                pass
            continue
        # control word
        w = word.decode("ascii")
        a = int(arg) if arg is not None else None
        if w == "bin":
            pos += max(0, a or 0)
            continue
        if w in CP_DEFAULT and st["dest"] is None and not stack[1:]:
            if w != "ansi" or cp == "cp1252":
                cp = CP_DEFAULT[w]
            continue
        if w == "ansicpg" and a:
            cp = _codec(f"cp{a}")
            continue
        if w == "uc":
            st["uc"] = max(0, a or 0)
            continue
        if w == "u" and a is not None:
            ch = a + 65536 if a < 0 else a
            try:
                emit(chr(ch))
            except ValueError:
                emit("\ufffd")
            skip_n = st["uc"]
            continue
        if st["info"] is not None and st["info"] in INFO_TIME and w in ("yr", "mo", "dy", "hr", "min", "sec"):
            time_parts.setdefault(st["info"], {})[w] = a or 0
            continue
        # destinations
        parent_skip = stack[-1]["skip"] if stack else False
        if w in SIDE_DEST and not parent_skip and st["dest"] in (None, "*"):
            st["side"] = SIDE_DEST[w]
            st["dest"] = w
            st["skip"] = False
            continue
        if w == "info":
            st["dest"] = "info"
            st["skip"] = True
            continue
        if st["dest"] == "info" and (w in INFO_TEXT or w in INFO_TIME):
            st["info"] = w
            info_buf.clear()
            continue
        if w == "stylesheet":
            st["dest"] = "stylesheet"
            st["skip"] = True
            continue
        if st["dest"] == "stylesheet" and w in ("s", "cs", "ds", "ts") and st["sty"] is None:
            st["sty"] = (a or 0) if w == "s" else -(a or 0) - 1
            sty_buf.clear()
            continue
        if w in ("fldinst",):
            st["skip"] = True
            st["dest"] = w
            continue
        if w in SKIP_DEST:
            st["skip"] = True
            st["dest"] = st["dest"] or w
            continue
        if star:
            continue                     # unknown \* destination: already skipped
        if st["skip"]:
            continue
        if w in ("par", "sect", "page"):
            end_para()
        elif w == "line":
            emit("\n")
        elif w == "tab":
            emit("\t")
        elif w == "cell" or w == "nestcell":
            emit("\t")
        elif w == "row" or w == "nestrow":
            end_para()
        elif w in SPECIAL:
            emit(SPECIAL[w])
        elif w == "b":
            st["b"] = a is None or a != 0
        elif w == "plain":
            st["b"] = False
        elif w == "pard":
            target().style = 0
            target().outline = None
        elif w == "s":
            target().style = a or 0
        elif w == "outlinelevel":
            target().outline = a
    flush_bytes()
    tail = "".join(para.text)
    if tail.strip():
        paras.append((tail, para.total > 0 and para.bold == para.total, para.style, para.outline))
    return {"paragraphs": paras, "info": info, "styles": {k: v for k, v in styles.items() if k >= 0},
            "side": side, "codepage": cp, "notes": notes}


def _decode_raw(b: bytes, cp: str) -> str:
    """Plain text in RTF is 7-bit, but writers sometimes leave raw 8-bit bytes."""
    try:
        return b.decode("ascii")
    except UnicodeDecodeError:
        return b.decode(_codec(cp), errors="replace")


def _is_heading(text: str, bold: bool, style_name: str | None, outline) -> bool:
    t = text.strip()
    if not t or "\n" in t:
        return False
    if style_name and re.match(r"(heading\s*\d|title)\b", style_name.lower()):
        return True
    if outline is not None and 0 <= outline < 9:
        return True
    if len(t) > 80 or t.endswith("."):
        return False
    if bold and re.search(r"[A-Za-z]", t):
        return True
    letters = [c for c in t if c.isalpha()]
    return len(letters) >= 4 and len(t) <= 60 and all(c.isupper() for c in letters)


@reader
class RtfReader(Reader):
    name = "rtf"
    version = 1
    types = ("rtf",)
    family = "office"

    def read(self, data, path, ctx):
        try:
            res = parse_rtf(data)
        except ReadError:
            raise
        except RecursionError:
            raise ReadError("RTF nested too deep")
        out = Parsed(notes=list(res["notes"]))
        info = res["info"]
        items = []
        no = 0
        for text, bold, style, outline in res["paragraphs"]:
            text = text.strip("\n")
            if not text.strip():
                continue
            no += 1
            sname = res["styles"].get(style)
            items.append({"text": text, "heading": _is_heading(text, bold, sname, outline), "no": no})
        base = {k: info[k] for k in ("title", "author", "created") if k in info}
        out.blocks.extend(section_blocks(items, base_fields=base))
        for kind, texts in res["side"].items():
            seen = []
            for t in texts:
                t = t.strip()
                if t and t not in seen:
                    seen.append(t)
            for k, t in enumerate(seen):
                out.blocks.append(Block(kind, t, kind if len(seen) == 1 else f"{kind} {k + 1}"))
        if info:
            out.blocks.append(Block("properties", kv_text(info), "document properties", fields=dict(info)))
        if not items:
            out.notes.append("RTF has no body text")
        text_all = "".join(b.text for b in out.blocks)
        bad = text_all.count("\ufffd")
        if bad:
            out.notes.append(f"{bad} characters could not be decoded with {res['codepage']}")
        return out
