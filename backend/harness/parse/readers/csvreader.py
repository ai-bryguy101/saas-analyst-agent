"""Delimited text (family "tabular"): CSV, TSV, semicolon and pipe files.

Rows go to a Table, never to text chunks; every row keeps its source line.
Cell values stay exactly as written ("6,285.81", "737,27-", "12/03/2023"):
the meaning of a number depends on the file's locale, and guessing it here
would hide the trap from the later steps (ADR-0019).

Quirks handled:
- encodings via textcodec (UTF-16 with BOM, cp1252, mixed lines);
- delimiter chosen by the steadiest field count (, ; tab |);
- '#' comment lines and title rows above the header become blocks;
- several sections in one file (blank line or comment between them, new
  header) become one table each;
- quoted fields with line breaks: the row's line is where it starts;
- short or long rows are padded or keep the extra cells in `_extra`;
- total and subtotal rows, and cells that hold spreadsheet formulas, are
  flagged in a `_flags` column (the rows stay: dropping them is a choice
  for the analyst, not the parser)."""
from __future__ import annotations

import csv
import io
import re

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, kv_text, reader
from harness.parse.textcodec import decode

csv.field_size_limit(50_000_000)
_TOTAL = re.compile(r"^\s*(grand\s+)?(sub)?totals?\b|^\s*gesamtsumme|^\s*summe\b|^\s*total:", re.I)
DELIMS = [",", ";", "\t", "|"]


def _records(text: str, delim: str):
    """Yield (start_line, end_line, row). Lines are 1-based physical lines."""
    rdr = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    prev = 0
    while True:
        try:
            row = next(rdr)
        except StopIteration:
            return
        except csv.Error as e:  # a NUL or a broken quote: keep going from the next line
            yield prev + 1, rdr.line_num, ["__csv_error__", str(e)]
            prev = rdr.line_num
            continue
        yield prev + 1, rdr.line_num, row
        prev = rdr.line_num


def pick_delimiter(text: str) -> str:
    sample = "\n".join(ln for ln in text[:200_000].splitlines()[:400] if not ln.startswith("#"))
    best, score = ",", -1.0
    for d in DELIMS:
        widths = [len(r) for _a, _b, r in _records(sample, d) if any(x.strip() for x in r)][:300]
        if not widths:
            continue
        common = max(set(widths), key=widths.count)
        if common < 2:
            continue
        s = widths.count(common) / len(widths) + min(common, 30) / 100
        if s > score:
            best, score = d, s
    return best


def _is_comment(row: list[str]) -> bool:
    return bool(row) and row[0].lstrip().startswith("#")


def _blank(row: list[str]) -> bool:
    return not any(x.strip() for x in row)


def _sections(recs):
    """Split records at blank lines and comment lines."""
    cur, comments = [], []
    for a, b, row in recs:
        if _blank(row) or _is_comment(row):
            if cur:
                yield cur, comments
                cur, comments = [], []
            if _is_comment(row):
                comments.append((a, b, row))
            continue
        cur.append((a, b, row))
    if cur or comments:
        yield cur, comments


def _header_index(rows: list[list[str]]) -> int:
    """Title rows sit above the header and are narrower than the table."""
    widths = [len([x for x in r if x.strip()]) for r in rows[:60]]
    full = [len(r) for r in rows[:60]]
    common = max(set(full), key=full.count)
    for i, r in enumerate(rows[:20]):
        if len(r) == common and widths[i] >= max(2, int(0.5 * common)):
            return i
    return 0


def _unique(cols: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for i, c in enumerate(cols):
        c = c.strip().lstrip("﻿") or f"column_{i + 1}"
        if c in seen:
            seen[c] += 1
            c = f"{c} ({seen[c]})"
        else:
            seen[c] = 1
        out.append(c)
    return out


@reader
class CsvReader(Reader):
    name = "csv"
    version = 1
    types = ("csv",)
    family = "tabular"
    PROSE_AVG = 60          # a column this long on average holds notes: rows also become blocks

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        out = Parsed(notes=list(notes))
        if not text.strip():
            out.notes.append("no rows")
            return out
        delim = pick_delimiter(text)
        recs = list(_records(text, delim))
        errors = [r for r in recs if r[2][:1] == ["__csv_error__"]]
        recs = [r for r in recs if r[2][:1] != ["__csv_error__"]]
        if errors:
            out.notes.append(f"{len(errors)} lines the csv module could not parse (first at line {errors[0][0]})")
        if not recs:
            raise ReadError("no records")
        sections = list(_sections(recs))
        # A short section of one-cell rows above or below a wider table is a title
        # ("Nordlicht ... Provisionsabrechnung 2024", "Effective as of: ..."), not a table.
        widest = max((max(len(r) for _a, _b, r in rows) for rows, _c in sections if rows), default=0)
        kept = []
        for rows, comments in sections:
            narrow = rows and len(rows) <= 5 and widest > 1 and all(
                len([x for x in r if x.strip()]) <= 1 for _a, _b, r in rows)
            if narrow:
                text_ = "\n".join(" ".join(x.strip() for x in r if x.strip()) for _a, _b, r in rows)
                out.blocks.append(Block("title_rows", text_.lstrip("\ufeff"),
                                        f"lines {rows[0][0]}-{rows[-1][1]}", tags=["title-rows"]))
                rows = []
            kept.append((rows, comments))
        sections = kept
        multi = len([s for s in sections if s[0]]) > 1
        for n, (rows, comments) in enumerate([s for s in sections if s[0] or s[1]], 1):
            if comments:
                out.blocks.append(Block("comment", "\n".join(delim.join(r) for _a, _b, r in comments),
                                        f"lines {comments[0][0]}-{comments[-1][1]}"))
            if not rows:
                continue
            name = f"section {n}" if multi else "rows"
            self._table(rows, name, delim, enc, out)
        return out

    def _table(self, recs, name, delim, enc, out: Parsed):
        rows = [r for _a, _b, r in recs]
        h = _header_index(rows)
        if h:
            title = "\n".join(delim.join(x for x in r if x.strip()) for r in rows[:h]).lstrip("\ufeff")
            out.blocks.append(Block("title_rows", title, f"lines {recs[0][0]}-{recs[h - 1][1]}",
                                    tags=["title-rows"]))
        header = rows[h]
        cols = _unique(header)
        width = len(cols)
        flags_needed = False
        extra_needed = False
        body = []
        importid = [i for i, (_a, _b, r) in enumerate(recs[h + 1:h + 4])
                    if sum(1 for x in r if x.startswith('{"ImportId"')) >= 0.8 * max(1, len([x for x in r if x]))]
        detail = set(importid) | {i - 1 for i in importid if i > 0}
        for i, (a, b, row) in enumerate(recs[h + 1:]):
            flags = []
            if len(row) < width:
                flags.append("short-row")
                row = row + [None] * (width - len(row))
                extra = None
            elif len(row) > width:
                flags.append("long-row")
                extra = delim.join(row[width:])
                row = row[:width]
                extra_needed = True
            else:
                extra = None
            if row and isinstance(row[0], str) and _TOTAL.match(row[0] or "") or \
                    any(isinstance(x, str) and _TOTAL.match(x) for x in row[:3] if x):
                flags.append("total-row")
            if any(isinstance(x, str) and x.startswith("=") and re.match(r"=[A-Z]+\(|=[A-Z]+\d", x) for x in row):
                flags.append("formula-text")
            if row == header:
                flags.append("repeated-header")
            if i in detail:
                flags.append("header-detail")   # survey exports: question text and import IDs
            if flags:
                flags_needed = True
            body.append((a, row, extra, flags))
        tcols = list(cols) + (["_extra"] if extra_needed else []) + (["_flags"] if flags_needed else [])
        t = Table(name, tcols)
        for a, row, extra, flags in body:
            vals = list(row)
            if extra_needed:
                vals.append(extra)
            if flags_needed:
                vals.append(",".join(flags) or None)
            t.add(vals, f"line {a}")
        out.tables.append(t)
        counts: dict[str, int] = {}
        for *_x, flags in body:
            for f in flags:
                counts[f] = counts.get(f, 0) + 1
        quirks = ", ".join(f"{k}: {v}" for k, v in counts.items()) or "none"
        dname = {"\t": "tab", ",": "comma", ";": "semicolon", "|": "pipe"}[delim]
        summary = (f"Table {name}: {len(body)} rows, {width} columns ({dname}-delimited, {enc}).\n"
                   f"Columns: {', '.join(cols)}\nRow flags: {quirks}")
        out.blocks.append(Block("table_summary", summary, f"line {recs[h][0]} (header)",
                                fields={"table": name, "rows": len(body), "columns": cols}))
        # Free-text columns (call notes, comments): rows are also prose blocks.
        lens = {c: 0 for c in cols}
        for _a, row, _e, _f in body[:500]:
            for c, v in zip(cols, row):
                lens[c] += len(v or "")
        n = max(1, min(len(body), 500))
        if body and max(lens.values()) / n >= self.PROSE_AVG:
            for a, row, _e, flags in body:
                fields = {c: v for c, v in zip(cols, row) if v not in (None, "")}
                out.blocks.append(Block("record", kv_text(fields), f"line {a}", fields=fields,
                                        tags=flags))
