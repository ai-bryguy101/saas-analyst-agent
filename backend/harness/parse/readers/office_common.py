"""Helpers the office readers share (docx, pptx, xlsx, rtf, pdf): headings to
section blocks, table rendering, header detection. No reader lives here."""
from __future__ import annotations

from harness.parse.model import Block, Table

SECTION_MAX = 3000          # characters before a long section is split
SMALL_TABLE = 60            # rows rendered in full as text


def cell_str(v) -> str:
    """A value as it reads in a "col: value" line."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    return str(v)


def render_rows(columns: list[str], rows: list[list], lines: list[str] | None = None,
                with_locator: bool = False) -> list[str]:
    """Rows as "col: value; col: value" lines (empty cells left out)."""
    out = []
    for i, r in enumerate(rows):
        parts = [f"{c}: {cell_str(v)}" for c, v in zip(columns, r) if cell_str(v) != ""]
        if not parts:
            continue
        s = "; ".join(parts)
        if with_locator and lines:
            s = f"{lines[i]}: {s}"
        out.append(s)
    return out


def table_blocks(t: Table, locator: str, title: str = "", tags: list[str] | None = None,
                 fields: dict | None = None) -> list[Block]:
    """A small table rendered in full ("table_text"), a big one summarised
    ("table_summary" with the columns and the first rows)."""
    head = (title + "\n") if title else ""
    f = {"table": t.name, "columns": list(t.columns), "rows": len(t.rows)}
    f.update(fields or {})
    if len(t.rows) <= SMALL_TABLE:
        body = "\n".join(render_rows(t.columns, t.rows))
        return [Block("table_text", head + body, locator, fields=f, tags=list(tags or []))]
    sample = render_rows(t.columns, t.rows[:5], t.lines[:5], with_locator=True)
    text = (head + f"Table {t.name}: {len(t.rows)} rows; columns: {', '.join(t.columns)}\n"
            + "First rows:\n" + "\n".join(sample))
    return [Block("table_summary", text, locator, fields=f, tags=list(tags or []))]


def unique_names(names: list[str], fallback: list[str]) -> list[str]:
    out, seen = [], set()
    for i, n in enumerate(names):
        n = " ".join(str(n).split()) if n not in (None, "") else fallback[i]
        base, k = n, 2
        while n in seen:
            n = f"{base} ({k})"
            k += 1
        seen.add(n)
        out.append(n)
    return out


def grid_table(name: str, rows: list[list[str]], first_row_no: int = 1,
               tags: list[str] | None = None) -> Table:
    """A table from a grid of cell strings: the first row is the header when
    every cell in it is filled and there is a row below; else col1..colN."""
    width = max((len(r) for r in rows), default=0)
    rows = [list(r) + [""] * (width - len(r)) for r in rows]
    fallback = [f"col{i + 1}" for i in range(width)]
    if len(rows) > 1 and all(str(v).strip() for v in rows[0]):
        cols, body, start = unique_names(rows[0], fallback), rows[1:], first_row_no + 1
    else:
        cols, body, start = fallback, rows, first_row_no
    t = Table(name, cols, tags=list(tags or []))
    for i, r in enumerate(body):
        t.add(r, f"row {start + i}")
    return t


def _short(h: str, n: int = 80) -> str:
    h = " ".join(h.split())
    return h if len(h) <= n else h[:n - 1] + "…"


def section_blocks(items: list[dict], unit: str = "paragraph", base_fields: dict | None = None) -> list[Block]:
    """Group paragraphs under their heading.

    items: dicts with "text", "heading" (bool), "no" (paragraph number),
    optional "tags". Each heading starts one "section" block holding the
    heading line and every paragraph up to the next heading. Text before the
    first heading becomes a section with locator "paragraphs a-b". Sections
    longer than SECTION_MAX characters are split ("... part 2")."""
    out: list[Block] = []
    groups: list[tuple[str | None, list[dict]]] = []
    for it in items:
        if it.get("heading"):
            groups.append((it["text"], [it]))
        elif groups:
            groups[-1][1].append(it)
        else:
            groups.append((None, [it]))
    used: dict[str, int] = {}
    for heading, members in groups:
        members = [m for m in members if m["text"].strip()]
        if not members:
            continue
        if heading is not None:
            name = _short(heading)
            used[name] = used.get(name, 0) + 1
            base_loc = f"section '{name}'" + (f" ({used[name]})" if used[name] > 1 else "")
        else:
            base_loc = None
        chunks: list[list[dict]] = [[]]
        size = 0
        for m in members:
            ln = len(m["text"]) + 1
            if chunks[-1] and size + ln > SECTION_MAX:
                chunks.append([])
                size = 0
            chunks[-1].append(m)
            size += ln
        for k, ch in enumerate(chunks):
            a, b = ch[0]["no"], ch[-1]["no"]
            span = f"{unit}s {a}-{b}" if a != b else f"{unit} {a}"
            if base_loc is None:
                loc = span
            else:
                loc = base_loc + (f" part {k + 1}" if len(chunks) > 1 else "")
            text = "\n".join(m["text"] for m in ch)
            if heading is not None and k > 0:
                text = f"{heading} (continued)\n" + text
            tags = sorted({t for m in ch for t in m.get("tags", [])})
            fields = dict(base_fields or {})
            fields.update({"heading": heading, unit + "s": span.split(" ", 1)[1]})
            out.append(Block("section", text, loc, fields=fields, tags=tags))
    return out


def looks_like_header(vals: list) -> bool:
    filled = [v for v in vals if v not in (None, "")]
    return len(filled) >= 2 and all(isinstance(v, str) and not v.startswith("=") for v in filled)
