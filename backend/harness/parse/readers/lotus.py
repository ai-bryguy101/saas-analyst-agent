"""Lotus 1-2-3 worksheets (.WK1 / .WKS), read from the binary record stream.

Each record is: opcode (uint16 LE), length (uint16 LE), body. Cell records
start with a format byte, column (uint16) and row (uint16):
  0x0D INTEGER  int16           0x0E NUMBER   float64
  0x0F LABEL    text + NUL; the first character is the alignment prefix
                (' left, " right, ^ centre, \\ repeat), dropped from the value
  0x10 FORMULA  cached float64 value, then the formula bytecode (kept as hex)
  0x33 STRING   text value of the string formula just before it
Other records (BOF, RANGE, column widths, print settings, ...) are skipped.
The output is the cell grid as a Table (columns A, B, ...; lines "row N") and
text blocks that pair each row's label with the header of each value."""
from __future__ import annotations

import struct
from pathlib import Path

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, reader

BOF, EOF, INTEGER, NUMBER, LABEL, FORMULA, STRING = 0x00, 0x01, 0x0D, 0x0E, 0x0F, 0x10, 0x33
_PREFIX = "'\"^\\|"


def col_letter(c: int) -> str:
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def _num(v: float):
    if v != v or v in (float("inf"), float("-inf")):
        return v
    return int(v) if float(v).is_integer() and abs(v) < 1e15 else v


def read_cells(data: bytes, codec: str = "cp437") -> tuple[dict, dict, list[str]]:
    """Returns ({(col, row): value}, {(col, row): info}, notes)."""
    if len(data) < 6 or struct.unpack("<H", data[:2])[0] != BOF:
        raise ReadError("wk1: no BOF record")
    cells: dict[tuple[int, int], object] = {}
    info: dict[tuple[int, int], dict] = {}
    notes: list[str] = []
    pos, last_formula = 0, None
    skipped: dict[int, int] = {}
    ended = False
    while pos + 4 <= len(data):
        op, ln = struct.unpack("<HH", data[pos:pos + 4])
        body = data[pos + 4:pos + 4 + ln]
        if len(body) < ln:
            notes.append(f"record 0x{op:02x} at byte {pos} cut short")
            break
        pos += 4 + ln
        if op == EOF:
            ended = True
            break
        if op in (INTEGER, NUMBER, LABEL, FORMULA) and ln >= 5:
            fmt, col, row = struct.unpack("<BHH", body[:5])
            key = (col, row)
            if op == INTEGER:
                cells[key] = struct.unpack("<h", body[5:7])[0]
            elif op == NUMBER:
                cells[key] = _num(struct.unpack("<d", body[5:13])[0])
            elif op == LABEL:
                s = body[5:].split(b"\x00")[0].decode(codec, errors="replace")
                align = s[0] if s and s[0] in _PREFIX else ""
                cells[key] = s[len(align):]
                info[key] = {"label": True, "align": align}
            else:
                val = _num(struct.unpack("<d", body[5:13])[0]) if ln >= 13 else None
                flen = struct.unpack("<H", body[13:15])[0] if ln >= 15 else 0
                cells[key] = val
                info[key] = {"formula": body[15:15 + flen].hex()}
                last_formula = key
            if op != FORMULA:
                last_formula = None
        elif op == STRING and last_formula is not None and ln >= 5:
            s = body[5:].split(b"\x00")[0].decode(codec, errors="replace")
            cells[last_formula] = s
            info[last_formula]["string_result"] = True
            last_formula = None
        else:
            skipped[op] = skipped.get(op, 0) + 1
    if not ended:
        notes.append("no EOF record: file may be cut short")
    return cells, info, notes


@reader
class LotusReader(Reader):
    name = "lotus_wk1"
    version = 1
    types = ("wk1",)
    family = "legacy"

    def read(self, data, path, ctx):
        cells, info, notes = read_cells(data)
        out = Parsed(notes=notes)
        if not cells:
            out.notes.append("worksheet has no cells")
            return out
        ncols = max(c for c, _ in cells) + 1
        rows = sorted({r for _, r in cells})
        letters = [col_letter(c) for c in range(ncols)]
        sheet = Path(path).stem.upper()
        table = Table(sheet, letters)
        for r in rows:
            table.add([cells.get((c, r)) for c in range(ncols)], f"row {r + 1}")
        out.tables.append(table)
        n_formula = sum(1 for v in info.values() if "formula" in v)
        if n_formula:
            out.notes.append(f"{n_formula} formula cells: cached values used, bytecode kept in block fields")

        # header row: the first row with 3+ cells that are all labels and some numbers below it
        header: dict[int, str] = {}
        header_row = None
        for r in rows:
            rc = [(c, cells[(c, r)]) for c in range(ncols) if (c, r) in cells]
            if len(rc) >= 3 and all(isinstance(v, str) for _, v in rc) and any(
                    isinstance(cells.get((c, r2)), (int, float)) for r2 in rows if r2 > r for c in range(ncols)):
                header, header_row = {c: v for c, v in rc}, r
                break

        lines, tags = [], []
        for r in rows:
            rc = [(c, cells[(c, r)]) for c in range(ncols) if (c, r) in cells]
            texts = [v for _, v in rc if isinstance(v, str)]
            up = " ".join(texts).upper()
            if "DRAFT" in up and "draft" not in tags:
                tags.append("draft")
            if "APPROVED" in up and "approved" not in tags:
                tags.append("approved")
            if r == header_row or not any(isinstance(v, (int, float)) for _, v in rc):
                lines.append(f"row {r + 1}: " + " | ".join(str(v) for _, v in rc))
                continue
            label = " ".join(str(v) for c, v in rc if isinstance(v, str))
            parts = []
            for c, v in rc:
                if isinstance(v, str):
                    continue
                head = header.get(c, col_letter(c))
                shown = f"{v:,}" if isinstance(v, (int, float)) else str(v)
                if "formula" in info.get((c, r), {}):
                    shown += " (formula)"
                parts.append(f"{head}: {shown}")
            lines.append(f"row {r + 1}: {label or '(no label)'} — " + " | ".join(parts))
        for k in range(0, len(lines), 60):
            chunk = lines[k:k + 60]
            first, last = chunk[0].split(":")[0], chunk[-1].split(":")[0]
            loc = f"rows {first[4:]}-{last[4:]}" if len(lines) > 60 else "sheet"
            fields = {"formulas": {f"{col_letter(c)}{r + 1}": v["formula"] for (c, r), v in info.items()
                                   if "formula" in v}} if n_formula and k == 0 else {}
            out.blocks.append(Block("sheet", "\n".join(chunk), loc, fields=fields, tags=list(tags)))
        title = next((v for (c, r), v in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0]))
                      if isinstance(v, str)), "")
        summ = (f"{Path(path).name}: Lotus 1-2-3 worksheet, {len(rows)} rows x {ncols} columns ({', '.join(letters)}), "
                f"{len(cells)} cells, {n_formula} formulas. Title: {title}."
                + (f" Header row {header_row + 1}: " + ", ".join(f"{col_letter(c)}={v}" for c, v in header.items())
                   if header else ""))
        out.blocks.insert(0, Block("table_summary", summ, "file",
                                   fields={"rows": len(rows), "columns": letters, "title": title},
                                   tags=list(tags)))
        return out
