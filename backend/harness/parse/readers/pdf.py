"""PDF documents via pdfplumber (text layer) and pypdf (form fields, encryption).

One "page" block per page (locator "page N"). Extras:
  * tables pdfplumber finds on a page become Tables ("page N table K") and a
    "table_text" block rendering each row as "col: value; col: value".
  * AcroForm fields (pypdf) become one "form_field" block listing name: value.
  * rotated pages (/Rotate 90 or 270, or text drawn sideways) come out of
    pdfplumber one word per line; the characters are turned back to upright
    before the words are grouped, so the page reads in normal order.
  * slanted text (a diagonal "COPY - REISSUED" stamp) is read along its own
    baseline and added as "[angled text: ...]" (tag "angled-text").
  * a page with no usable text layer but a page-sized image is a scan: it is
    rendered with pypdfium2 and handed to ctx.images.read_page(...). With no
    image reader set, a "page_unread" block keeps the page visible.
  * encrypted (with a real password) or broken files raise ReadError."""
from __future__ import annotations

import io
import logging

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, reader
from harness.parse.readers.office_common import grid_table, table_blocks

for _name in ("pdfminer", "pypdf", "pdfplumber"):
    logging.getLogger(_name).setLevel(logging.ERROR)

MIN_TEXT = 20             # non-space characters for a page to count as having text
SCALE = 2.0               # render scale for scanned pages (72 dpi * 2)


def _nonspace(s: str) -> int:
    return sum(1 for c in s if not c.isspace())


def _derotate_chars(chars: list[dict], width: float, height: float) -> list[dict]:
    """Turn sideways characters upright. pdfplumber gives each character a
    direction; for "ttb" (page turned 90 degrees) and "btt" (270) we swap the
    axes so lines run left to right again, then the normal word grouping works."""
    out = []
    for ch in chars:
        c = dict(ch)
        d = _char_dir(ch)
        if d == "ttb":
            x0, x1 = ch["top"], ch["bottom"]
            top, bottom = width - ch["x1"], width - ch["x0"]
        elif d == "btt":
            x0, x1 = height - ch["bottom"], height - ch["top"]
            top, bottom = ch["x0"], ch["x1"]
        elif d == "rtl":
            x0, x1 = width - ch["x1"], width - ch["x0"]
            top, bottom = height - ch["bottom"], height - ch["top"]
        else:
            out.append(c)
            continue
        c.update(x0=x0, x1=x1, top=top, bottom=bottom, doctop=top, upright=True,
                 width=x1 - x0, height=bottom - top)
        out.append(c)
    return out


def _char_dir(ch: dict) -> str:
    """Reading direction of one character from its text matrix."""
    m = ch.get("matrix")
    if not m:
        return "ltr" if ch.get("upright", True) else "ttb"
    a, b, c, d = m[0], m[1], m[2], m[3]
    if abs(a) >= abs(b):
        return "ltr" if a > 0 else "rtl"
    # PDF coordinates grow upward: b < 0 means the baseline runs down the page
    return "ttb" if b < 0 else "btt"


def _is_angled(ch: dict) -> bool:
    """Text drawn at a slant (a diagonal "COPY" stamp), not along an axis."""
    m = ch.get("matrix")
    if not m:
        return False
    a, b = abs(m[0]), abs(m[1])
    return min(a, b) > 0.05 * max(a, b, 1e-9)


def _angled_text(chars: list[dict]) -> list[str]:
    """Slanted characters joined along their own baseline, one string per line."""
    pts = []
    for ch in chars:
        a, b, _c, _d, e, f = ch["matrix"]
        n = (a * a + b * b) ** 0.5 or 1.0
        ua, ub = a / n, b / n
        pts.append(((round(ua, 2), round(ub, 2)), -e * ub + f * ua, e * ua + f * ub,
                    float(ch.get("size") or 10), ch["text"]))
    pts.sort(key=lambda p: (p[0], -p[1]))
    groups: list[list] = []
    for p in pts:
        g = groups[-1] if groups else None
        if g and g[0][0] == p[0] and abs(g[-1][1] - p[1]) < 0.5 * p[3]:
            g.append(p)
        else:
            groups.append([p])
    out = []
    for g in groups:
        s = " ".join("".join(p[4] for p in sorted(g, key=lambda p: p[2])).split())
        if s:
            out.append(s)
    return out


def _page_text(page) -> tuple[str, bool, list[str]]:
    """(text, was_rotated, angled lines). Sideways text is turned upright first;
    slanted text (stamps, watermarks) is read separately along its baseline."""
    chars = page.chars
    if not chars:
        return "", False, []
    angled = [c for c in chars if _is_angled(c)]
    if angled:
        page = page.filter(lambda o: not (o.get("object_type") == "char" and _is_angled(o)))
        chars = [c for c in chars if not _is_angled(c)]
    extra = _angled_text(angled) if angled else []
    if not chars:
        return "", False, extra
    dirs = [_char_dir(c) for c in chars]
    sideways = sum(1 for d in dirs if d != "ltr")
    if sideways and sideways >= len(chars) * 0.5:
        from pdfplumber.utils import extract_text
        fixed = _derotate_chars(chars, float(page.width), float(page.height))
        return extract_text(fixed, x_tolerance=3, y_tolerance=3), True, extra
    return page.extract_text(x_tolerance=3, y_tolerance=3) or "", False, extra


def _scan_image(page) -> bool:
    """True when one image covers most of the page."""
    area = float(page.width) * float(page.height)
    for im in page.images:
        w = abs(float(im["x1"]) - float(im["x0"]))
        h = abs(float(im["bottom"]) - float(im["top"]))
        if area and w * h >= 0.5 * area:
            return True
    return False


def _render_png(data: bytes, index: int) -> bytes:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        img = doc[index].render(scale=SCALE).to_pil()
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    finally:
        doc.close()


def _cell(v) -> str:
    return "" if v is None else " ".join(str(v).split())


def _form_fields(reader_) -> dict:
    try:
        fields = reader_.get_fields() or {}
    except Exception:
        return {}
    out = {}
    for name, f in fields.items():
        v = f.get("/V") if hasattr(f, "get") else None
        if v is None:
            v = ""
        if isinstance(v, bytes):
            v = v.decode("latin-1", "replace")
        out[str(name)] = str(v)
    return out


def _meta(reader_) -> dict:
    out = {}
    try:
        md = reader_.metadata or {}
        for k in ("/Title", "/Author", "/Subject", "/Creator", "/Producer", "/CreationDate", "/ModDate"):
            v = md.get(k)
            if v:
                out[k[1:].lower()] = str(v)
    except Exception:
        pass
    return out


@reader
class PdfReader(Reader):
    name = "pdf_pages"
    version = 1
    types = ("pdf",)
    family = "office"

    def read(self, data, path, ctx):
        import pdfplumber
        import pypdf

        try:
            pr = pypdf.PdfReader(io.BytesIO(data), strict=False)
        except Exception as e:
            raise ReadError(f"PDF is broken: {type(e).__name__}: {e}")
        password = None
        if pr.is_encrypted:
            try:
                ok = pr.decrypt("")
            except Exception as e:
                raise ReadError(f"PDF is encrypted and cannot be opened: {e}")
            if not ok:
                raise ReadError("PDF is encrypted with a password; cannot read it")
            password = ""
        try:
            pdf = pdfplumber.open(io.BytesIO(data), password=password)
        except Exception as e:
            raise ReadError(f"PDF is broken: {type(e).__name__}: {e}")

        out = Parsed()
        meta = _meta(pr)
        with pdf:
            n = len(pdf.pages)
            if n == 0:
                raise ReadError("PDF has no pages")
            for i, page in enumerate(pdf.pages):
                no = i + 1
                loc = f"page {no}"
                try:
                    text, rotated, angled = _page_text(page)
                except Exception as e:
                    out.notes.append(f"page {no}: text extraction failed ({type(e).__name__}: {e})")
                    text, rotated, angled = "", False, []
                if angled:
                    text = (text + "\n" if text else "") + "\n".join(f"[angled text: {a}]" for a in angled)
                rot = int(page.rotation or 0) % 360
                if _nonspace(text) < MIN_TEXT and _scan_image(page):
                    self._scan(data, path, ctx, out, i, n, text)
                    continue
                tags = []
                fields = {"page": no}
                if rot:
                    fields["rotation"] = rot
                if angled:
                    tags.append("angled-text")
                    fields["angled_text"] = angled
                if rotated:
                    tags.append("rotated-page")
                    out.notes.append(f"page {no}: text runs sideways (page rotation {rot}); turned upright for reading order")
                if i == 0 and meta:
                    fields.update(meta)
                if _nonspace(text) == 0:
                    tags.append("no-text")
                out.blocks.append(Block("page", text, loc, fields=fields, tags=tags))
                if not rotated:
                    try:
                        found = page.extract_tables()
                    except Exception:
                        found = []
                    for k, rows in enumerate(found or []):
                        if not rows or len(rows) < 2:
                            continue
                        rows = [[_cell(v) for v in r] for r in rows]
                        rows = [r for r in rows if any(r)]
                        if len(rows) < 2:
                            continue
                        t = grid_table(f"page {no} table {k + 1}", rows)
                        out.tables.append(t)
                        out.blocks.extend(table_blocks(t, f"page {no} table {k + 1}", fields={"page": no}))
        ff = _form_fields(pr)
        if ff:
            out.blocks.append(Block("form_field", "\n".join(f"{k}: {v}" for k, v in ff.items()), "form fields",
                                    fields=ff, tags=["acroform"]))
        return out

    def _scan(self, data, path, ctx, out: Parsed, i: int, n: int, text: str):
        no = i + 1
        if ctx.images is None:
            out.notes.append(f"page {no}: image-only page, no image reader set")
            out.blocks.append(Block("page_unread", "[image-only page not read]", f"page {no}",
                                    fields={"page": no}, tags=["needs-image-reader"]))
            return
        try:
            png = _render_png(data, i)
        except Exception as e:
            out.notes.append(f"page {no}: could not render the scanned page ({type(e).__name__}: {e})")
            out.blocks.append(Block("page_unread", "[image-only page not read]", f"page {no}",
                                    fields={"page": no}, tags=["needs-image-reader"]))
            return
        res = ctx.images.read_page(png, path, no, n)
        out.extend(res)
