"""Excel 97-2003 workbooks (.xls, BIFF8) via xlrd.

Each sheet becomes a Table (lines "row N", Excel's 1-based row numbers) and
one or more text blocks that render the rows as "header: value" pairs, so the
words in a small reference sheet are found by text search.

Quirks kept visible:
  * merged cells: xlrd puts the value in the top-left cell only; merges are
    listed in the notes and the summary.
  * formulas: xlrd gives the cached result. A formula saved without a cached
    value (common for files written by scripts) is found by scanning the BIFF
    FORMULA records; its formula text is decoded and the cell is flagged
    "formula-no-cached-value".
  * hidden / very hidden sheets are tagged.
  * dates (number cells with a date format) become ISO strings."""
from __future__ import annotations

import struct
from datetime import datetime

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, reader

try:
    import xlrd
    from xlrd import formula as _xf
except ImportError:          # pragma: no cover
    xlrd = None
    _xf = None


def col_letter(c: int) -> str:
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


# ---------------------------------------------------------------- BIFF formula scan

_BINOP = {0x03: "+", 0x04: "-", 0x05: "*", 0x06: "/", 0x07: "^", 0x08: "&", 0x09: "<",
          0x0A: "<=", 0x0B: "=", 0x0C: ">=", 0x0D: ">", 0x0E: "<>"}


def _ref(row: int, colw: int) -> str:
    col = colw & 0x3FFF
    col_rel, row_rel = bool(colw & 0x4000), bool(colw & 0x8000)
    return f"{'' if col_rel else '$'}{col_letter(col)}{'' if row_rel else '$'}{row + 1}"


def decode_rgce(b: bytes) -> str:
    """BIFF8 cell formula tokens -> text like 'SUM(E4:E12)'. Unknown tokens
    raise ValueError (the caller then keeps the hex)."""
    st: list[str] = []
    i = 0
    funcs = _xf.func_defs if _xf else {}
    while i < len(b):
        t = b[i]
        i += 1
        if t in _BINOP:
            r, l = st.pop(), st.pop()
            st.append(f"{l}{_BINOP[t]}{r}")
        elif t == 0x12:
            st.append("+" + st.pop())
        elif t == 0x13:
            st.append("-" + st.pop())
        elif t == 0x14:
            st.append(st.pop() + "%")
        elif t == 0x15:
            st.append(f"({st.pop()})")
        elif t == 0x16:
            st.append("")
        elif t == 0x17:
            n, flags = b[i], b[i + 1]
            i += 2
            if flags & 1:
                s = b[i:i + 2 * n].decode("utf-16-le")
                i += 2 * n
            else:
                s = b[i:i + n].decode("latin-1")
                i += n
            st.append('"' + s.replace('"', '""') + '"')
        elif t == 0x19:
            grbit = b[i]
            i += 3
            if grbit & 0x04:                      # tAttrChoose: jump table
                n = struct.unpack("<H", b[i - 2:i])[0]
                i += 2 * (n + 1)
            if grbit & 0x10:                      # tAttrSum: SUM of one argument
                st.append(f"SUM({st.pop()})")
        elif t == 0x1C:
            st.append({0: "#NULL!", 7: "#DIV/0!", 15: "#VALUE!", 23: "#REF!", 29: "#NAME?", 36: "#NUM!", 42: "#N/A"}.get(b[i], "#ERR"))
            i += 1
        elif t == 0x1D:
            st.append("TRUE" if b[i] else "FALSE")
            i += 1
        elif t == 0x1E:
            st.append(str(struct.unpack("<H", b[i:i + 2])[0]))
            i += 2
        elif t == 0x1F:
            v = struct.unpack("<d", b[i:i + 8])[0]
            st.append(str(int(v)) if v.is_integer() else repr(v))
            i += 8
        elif t >= 0x20:
            base = t & 0x1F                       # class bits 0x20/0x40/0x60 dropped
            if base == 0x00:
                raise ValueError("array constant")
            elif base == 0x01:                    # ptgFunc: fixed argument count
                idx = struct.unpack("<H", b[i:i + 2])[0]
                i += 2
                name, _mn, _mx, _f, nargs = funcs.get(idx, (f"FUNC{idx}", 0, 0, 0, 0))[:5]
                args = [st.pop() for _ in range(nargs)][::-1] if nargs else []
                st.append(f"{name}({','.join(args)})")
            elif base == 0x02:                    # ptgFuncVar
                nargs = b[i] & 0x7F
                idx = struct.unpack("<H", b[i + 1:i + 3])[0] & 0x7FFF
                i += 3
                name = funcs.get(idx, (f"FUNC{idx}",))[0]
                args = [st.pop() for _ in range(nargs)][::-1]
                st.append(f"{name}({','.join(args)})")
            elif base == 0x03:                    # ptgName
                i += 4
                st.append("NAME")
            elif base in (0x04, 0x0C):            # ptgRef, ptgRefN
                row, colw = struct.unpack("<HH", b[i:i + 4])
                i += 4
                st.append(_ref(row, colw))
            elif base in (0x05, 0x0D):            # ptgArea, ptgAreaN
                r1, r2, c1, c2 = struct.unpack("<HHHH", b[i:i + 8])
                i += 8
                st.append(f"{_ref(r1, c1)}:{_ref(r2, c2)}")
            elif base in (0x06, 0x07):            # mem area / mem err: sub-expression follows
                i += 6
            elif base in (0x08, 0x09):            # mem no mem / mem func
                i += 2
            elif base == 0x0A:
                i += 4
                st.append("#REF!")
            elif base == 0x0B:
                i += 8
                st.append("#REF!")
            elif base == 0x19:
                i += 6
                st.append("NAME")
            elif base == 0x1A:
                _x, row, colw = struct.unpack("<HHH", b[i:i + 6])
                i += 6
                st.append(_ref(row, colw))
            elif base == 0x1B:
                _x, r1, r2, c1, c2 = struct.unpack("<HHHHH", b[i:i + 10])
                i += 10
                st.append(f"{_ref(r1, c1)}:{_ref(r2, c2)}")
            else:
                raise ValueError(f"token 0x{t:02x}")
        else:
            raise ValueError(f"token 0x{t:02x}")
    if len(st) != 1:
        raise ValueError("unbalanced formula")
    return "=" + st[0]


def scan_formulas(data: bytes) -> dict[int, dict[tuple[int, int], dict]]:
    """{sheet index: {(row, col): {"formula": text, "cached": bool}}} from the
    raw BIFF8 Workbook stream. Best effort: returns {} on any problem."""
    try:
        from xlrd import compdoc
        import io
        doc = compdoc.CompDoc(data, logfile=io.StringIO())
        s = doc.get_named_stream("Workbook") or doc.get_named_stream("Book")
    except Exception:
        return {}
    if not s:
        return {}
    offsets: list[int] = []
    pos = 0
    out: dict[int, dict] = {}
    while pos + 4 <= len(s):              # globals: BOUNDSHEET records
        op, ln = struct.unpack("<HH", s[pos:pos + 4])
        if op == 0x85:
            offsets.append(struct.unpack("<I", s[pos + 4:pos + 8])[0])
        pos += 4 + ln
        if op == 0x0A:                     # EOF of the globals
            break
    for si, off in enumerate(offsets):
        cells: dict[tuple[int, int], dict] = {}
        pos = off
        while pos + 4 <= len(s):
            op, ln = struct.unpack("<HH", s[pos:pos + 4])
            body = s[pos + 4:pos + 4 + ln]
            pos += 4 + ln
            if op == 0x0A:
                break
            if op == 0x06 and ln >= 22:
                row, col = struct.unpack("<HH", body[:4])
                res = body[6:14]
                cached = True
                if res[6:8] == b"\xff\xff" and res[0] == 3:
                    cached = False                 # result type 3: empty string
                flen = struct.unpack("<H", body[20:22])[0]
                try:
                    text = decode_rgce(body[22:22 + flen])
                except Exception:
                    text = "(formula " + body[22:22 + flen].hex() + ")"
                cells[(row, col)] = {"formula": text, "cached": cached}
        out[si] = cells
    return out


# ---------------------------------------------------------------- reader


def _cell_value(cell, datemode):
    t = cell.ctype
    if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if t == xlrd.XL_CELL_TEXT:
        return cell.value if cell.value != "" else None
    if t == xlrd.XL_CELL_NUMBER:
        v = cell.value
        return int(v) if float(v).is_integer() and abs(v) < 1e15 else v
    if t == xlrd.XL_CELL_DATE:
        try:
            dt = xlrd.xldate_as_datetime(cell.value, datemode)
            return dt.date().isoformat() if dt.time() == datetime.min.time() else dt.isoformat(sep=" ")
        except Exception:
            return cell.value
    if t == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if t == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERR")
    return cell.value


def _header_row(grid: list[list]) -> int | None:
    """First of the top 10 rows that is all text with the most filled cells."""
    best, best_n = None, 1
    for r, row in enumerate(grid[:10]):
        vals = [v for v in row if v not in (None, "")]
        if len(vals) > best_n and all(isinstance(v, str) for v in vals):
            best, best_n = r, len(vals)
    return best


@reader
class XlsReader(Reader):
    name = "xls_biff"
    version = 1
    types = ("xls",)
    family = "legacy"

    def read(self, data, path, ctx):
        if xlrd is None:
            raise ReadError("xlrd is not installed")
        try:        # formatting_info=True is needed for merged cell ranges
            wb = xlrd.open_workbook(file_contents=data, formatting_info=True, logfile=_Null())
        except Exception:
            try:
                wb = xlrd.open_workbook(file_contents=data, formatting_info=False, logfile=_Null())
            except Exception as e:
                raise ReadError(f"xlrd: {e}")
        formulas = scan_formulas(data)
        out = Parsed()
        summary: list[str] = [f"{path.rsplit('/', 1)[-1]}: Excel 97-2003 workbook, {wb.nsheets} sheets"
                              + (", 1904 date system" if wb.datemode else "") + "."]
        for si in range(wb.nsheets):
            sh = wb.sheet_by_index(si)
            vis = {0: None, 1: "hidden-sheet", 2: "very-hidden-sheet"}.get(sh.visibility)
            tags = [vis] if vis else []
            fcells = formulas.get(si, {})
            grid = [[_cell_value(sh.cell(r, c), wb.datemode) for c in range(sh.ncols)] for r in range(sh.nrows)]
            no_cache = []
            for (r, c), f in fcells.items():
                if r < sh.nrows and c < sh.ncols and not f["cached"]:
                    no_cache.append((r, c))
                    grid[r][c] = None
            if no_cache:
                tags.append("formula-no-cached-value")
            letters = [col_letter(c) for c in range(sh.ncols)]
            hr = _header_row(grid)
            if hr is not None:
                names, seen = [], set()
                for c in range(sh.ncols):
                    n = str(grid[hr][c]).strip() if grid[hr][c] not in (None, "") else letters[c]
                    if n in seen:
                        n = f"{n} ({letters[c]})"
                    seen.add(n)
                    names.append(n)
            else:
                names = letters
            start = hr + 1 if hr is not None else 0
            table = Table(sh.name, list(names) + (["_formulas"] if fcells else []), tags=list(tags))
            for r in range(start, sh.nrows):
                row = grid[r]
                if all(v in (None, "") for v in row):
                    continue
                extra = []
                if fcells:
                    fs = [f"{letters[c]}{r + 1}{fcells[(r, c)]['formula']}"
                          + ("" if fcells[(r, c)]["cached"] else " (no cached value)")
                          for c in range(sh.ncols) if (r, c) in fcells]
                    extra = ["; ".join(fs) or None]
                table.add(list(row) + extra, f"row {r + 1}")
            out.tables.append(table)
            merges = [f"{col_letter(c1)}{r1 + 1}:{col_letter(c2 - 1)}{r2}" for r1, r2, c1, c2 in sh.merged_cells]
            if merges:
                out.notes.append(f"sheet {sh.name}: merged cells {', '.join(merges)} (value kept in the top-left cell)")
            if vis:
                out.notes.append(f"sheet {sh.name} is {vis.replace('-sheet', '')}")
            if no_cache:
                out.notes.append(f"sheet {sh.name}: {len(no_cache)} formulas saved without a cached value "
                                 f"(cells left empty; formula text in _formulas)")
            # text rendering
            lines = []
            for r in range(sh.nrows):
                row = grid[r]
                cells = []
                for c, v in enumerate(row):
                    f = fcells.get((r, c))
                    if v in (None, "") and not f:
                        continue
                    shown = "" if v in (None, "") else (f"{v:,}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v))
                    if f:
                        shown = (shown + " " if shown else "") + f"[{f['formula']}" + ("" if f["cached"] else ", no cached value") + "]"
                    if hr is not None and r > hr:
                        cells.append(f"{names[c]}: {shown}")
                    else:
                        cells.append(shown)
                if cells:
                    lines.append(f"row {r + 1}: " + " | ".join(cells))
            for k in range(0, max(len(lines), 1), 80):
                chunk = lines[k:k + 80]
                if not chunk:
                    break
                loc = f"sheet {sh.name}" if len(lines) <= 80 else \
                    f"sheet {sh.name} rows {chunk[0].split(':')[0][4:]}-{chunk[-1].split(':')[0][4:]}"
                head = f"Sheet {sh.name}" + (f" ({vis})" if vis else "") + "\n"
                out.blocks.append(Block("sheet", head + "\n".join(chunk), loc,
                                        fields={"sheet": sh.name, "merged": merges} if merges else {"sheet": sh.name},
                                        tags=list(tags)))
            summary.append(f"Sheet {sh.name}{' (' + vis + ')' if vis else ''}: {len(table.rows)} data rows, "
                           f"columns {', '.join(names)}"
                           + (f"; header row {hr + 1}" if hr is not None else "")
                           + (f"; merged {', '.join(merges)}" if merges else "")
                           + (f"; {len(fcells)} formulas ({len(no_cache)} without cached value)" if fcells else "")
                           + ".")
        out.blocks.insert(0, Block("table_summary", "\n".join(summary), "file",
                                   fields={"sheets": [wb.sheet_by_index(i).name for i in range(wb.nsheets)]},
                                   tags=sorted({t for tb in out.tables for t in tb.tags})))
        return out


class _Null:
    def write(self, *_a):
        pass
