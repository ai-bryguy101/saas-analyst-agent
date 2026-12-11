"""Excel workbooks (.xlsx / .xlsm) via openpyxl.

The workbook is loaded twice: data_only=True for the values Excel cached,
data_only=False for the formulas. Each sheet becomes one Table (Excel row
numbers as "row N" lines) and text blocks.

  * header row: the first of the top rows that is all text, has at least two
    cells and is about as wide as the rows below it; rows above it are title
    rows (kept in the text, not in the table). No such row: columns are the
    column letters and every row is data.
  * a formula saved without a cached value: the cell is None, the formula is
    kept in the "_formulas" column and the sheet's "formulas" block, the
    table is tagged "formula-no-cached-value" and a note is written.
  * hidden / very hidden sheets are tagged; merged ranges are noted.
  * dates become ISO strings; workbooks saved with the 1904 date system are
    converted with that epoch (openpyxl reads workbookPr date1904) and noted.
  * cell comments become "comment" blocks; solid cell fills (a yellow
    "manual match" row) go to a "_highlight" column and the text.
  * small sheets (<= 60 rows) are rendered in full as text; big sheets get a
    "table_summary" block."""
from __future__ import annotations

import datetime as _dt
import io
import warnings
import zipfile

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, kv_text, reader
from harness.parse.readers.office_common import SMALL_TABLE, cell_str, looks_like_header, unique_names


def col_letter(c: int) -> str:
    """0-based column index -> letters."""
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def conv(v):
    """A cached cell value as stored, dates as ISO strings."""
    if isinstance(v, _dt.datetime):
        if v.time() == _dt.time(0, 0):
            return v.date().isoformat()
        return v.isoformat(sep=" ")
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dt.timedelta):
        return str(v)
    if isinstance(v, str):
        return v if v != "" else None
    return v


def formula_of(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v if v.startswith("=") and len(v) > 1 else None
    text = getattr(v, "text", None)          # ArrayFormula
    if isinstance(text, str):
        return text if text.startswith("=") else "=" + text
    if type(v).__name__ == "DataTableFormula":
        return "{=TABLE()}"
    return None


def show(v) -> str:
    return cell_str(v)


_COLOR_NAMES = {"FFFF00": "yellow", "FF0000": "red", "00FF00": "green", "92D050": "green", "00B050": "green",
                "FFC000": "orange", "FFEB9C": "light yellow", "FFC7CE": "light red", "C6EFCE": "light green",
                "0000FF": "blue", "BDD7EE": "light blue", "D9D9D9": "grey", "BFBFBF": "grey"}


def fill_of(cell) -> str | None:
    """A cell's solid background colour, e.g. "yellow (FFFF00)"; None if none/white."""
    f = getattr(cell, "fill", None)
    if f is None or f.fill_type != "solid":
        return None
    c = f.fgColor
    rgb = getattr(c, "rgb", None)
    if isinstance(rgb, str):
        rgb = rgb[-6:].upper()
        if rgb == "FFFFFF":
            return None
        name = _COLOR_NAMES.get(rgb)
        return f"{name} ({rgb})" if name else rgb
    theme = getattr(c, "theme", None)
    if isinstance(theme, int):
        return f"theme colour {theme}"
    idx = getattr(c, "indexed", None)
    if isinstance(idx, int) and idx not in (64,):
        return f"indexed colour {idx}"
    return None


def find_header(grid: list[list], filled: list[list[bool]]) -> int | None:
    rows = [i for i, r in enumerate(filled) if any(r)]
    for k, i in enumerate(rows[:10]):
        if k + 1 >= len(rows):
            break
        vals = grid[i]
        if not looks_like_header(vals) or any(f and v is None for v, f in zip(vals, filled[i])):
            continue
        n = sum(filled[i])
        below = [sum(filled[j]) for j in rows[k + 1:k + 31]]
        if below and n >= 0.8 * max(below):
            return i
    return None


@reader
class XlsxReader(Reader):
    name = "xlsx"
    version = 1
    types = ("xlsx",)
    family = "office"

    def read(self, data, path, ctx):
        import openpyxl
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                wv = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
                wf = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
        except (zipfile.BadZipFile, KeyError, ValueError, TypeError, OSError) as e:
            raise ReadError(f"openpyxl cannot open the workbook: {type(e).__name__}: {e}")
        out = Parsed()
        epoch1904 = wv.epoch.year == 1904
        summary = [f"{path.rsplit('/', 1)[-1]}: Excel workbook, {len(wv.sheetnames)} sheets"
                   + (", 1904 date system" if epoch1904 else "") + "."]
        if epoch1904:
            out.notes.append("workbook uses the 1904 date system (dates converted from 1904-01-01)")
        all_tags: set[str] = {"date-1904"} if epoch1904 else set()

        for name in wv.sheetnames:
            sv, sf = wv[name], wf[name]
            state = getattr(sv, "sheet_state", "visible")
            tags = {"hidden": ["hidden-sheet"], "veryHidden": ["very-hidden-sheet"]}.get(state, [])
            if epoch1904:
                tags = tags + ["date-1904"]
            if type(sv).__name__ == "Chartsheet":
                out.blocks.append(Block("sheet", f"Sheet {name}: chart sheet (no cells)", f"sheet {name}",
                                        fields={"sheet": name}, tags=tags))
                continue
            maxr, maxc = sv.max_row or 0, sv.max_column or 0
            grid: list[list] = []
            forms: dict[tuple[int, int], str] = {}
            fills: dict[int, list[str]] = {}
            for row in sv.iter_rows(min_row=1, max_row=maxr, max_col=maxc):
                for cell in row:
                    col = fill_of(cell)
                    if col and (cell.value is not None):
                        lst = fills.setdefault(cell.row - 1, [])
                        if col not in lst:
                            lst.append(col)
            for r_i, (rv, rf) in enumerate(zip(sv.iter_rows(min_row=1, max_row=maxr, max_col=maxc, values_only=True),
                                               sf.iter_rows(min_row=1, max_row=maxr, max_col=maxc, values_only=True))):
                row = [conv(v) for v in rv]
                for c_i, fv in enumerate(rf):
                    f = formula_of(fv)
                    if f:
                        forms[(r_i, c_i)] = f
                grid.append(row)
            # trim empty trailing rows / columns
            used_c = 0
            used_r = 0
            for r_i, row in enumerate(grid):
                for c_i, v in enumerate(row):
                    if v is not None or (r_i, c_i) in forms:
                        used_c = max(used_c, c_i + 1)
                        used_r = max(used_r, r_i + 1)
            grid = [row[:used_c] for row in grid[:used_r]]
            filled = [[(v is not None or (r_i, c_i) in forms) for c_i, v in enumerate(row)]
                      for r_i, row in enumerate(grid)]
            no_cache = sorted(k for k, f in forms.items() if k[0] < used_r and grid[k[0]][k[1]] is None)
            if no_cache:
                tags = tags + ["formula-no-cached-value"]
            letters = [col_letter(c) for c in range(used_c)]
            hr = find_header(grid, filled)
            if hr is not None:
                cols = unique_names([grid[hr][c] for c in range(used_c)], letters)
                start = hr + 1
                titles = [(r_i, row) for r_i, row in enumerate(grid[:hr]) if any(filled[r_i])]
            else:
                cols, start, titles = list(letters), 0, []
            has_f = bool(forms)
            has_fill = any(r >= start for r in fills)
            if has_fill:
                tags = tags + ["highlighted-cells"]
            table = Table(name, cols + (["_formulas"] if has_f else []) + (["_highlight"] if has_fill else []),
                          tags=list(tags))
            for r_i in range(start, len(grid)):
                if not any(filled[r_i]):
                    continue
                extra = []
                if has_f:
                    fs = [f"{letters[c]}{r_i + 1}{forms[(r_i, c)]}" + (" (no cached value)" if grid[r_i][c] is None else "")
                          for c in range(used_c) if (r_i, c) in forms]
                    extra = ["; ".join(fs) or None]
                if has_fill:
                    extra.append(", ".join(fills[r_i]) if r_i in fills else None)
                table.add(list(grid[r_i]) + extra, f"row {r_i + 1}")
            out.tables.append(table)
            all_tags.update(tags)

            merges = [str(m) for m in sv.merged_cells.ranges]
            if merges:
                out.notes.append(f"sheet {name}: merged cells {', '.join(merges[:30])}"
                                 + (" ..." if len(merges) > 30 else "") + " (value kept in the top-left cell)")
            if state != "visible":
                out.notes.append(f"sheet {name} is {state}")
            if no_cache:
                out.notes.append(f"sheet {name}: {len(no_cache)} formulas saved without a cached value "
                                 f"(cells left empty; formula text in _formulas and the formulas block)")
            hidden_rows = [k for k, d in sv.row_dimensions.items() if d.hidden]
            hidden_cols = [k for k, d in sv.column_dimensions.items() if d.hidden]
            if has_fill:
                n_hl = sum(1 for r in fills if r >= start)
                out.notes.append(f"sheet {name}: {n_hl} rows with highlighted cells (colour in _highlight)")
            if hidden_rows or hidden_cols:
                out.notes.append(f"sheet {name}: hidden rows {hidden_rows[:20]} hidden columns {hidden_cols[:20]}")

            head = f"Sheet {name}" + (f" ({state})" if state != "visible" else "")
            title_lines = [" | ".join(show(v) for v in row if v is not None) for _r, row in titles]
            base_fields = {"sheet": name, "state": state}
            if merges:
                base_fields["merged"] = merges
            if hr is not None:
                base_fields["header_row"] = hr + 1
            if len(table.rows) <= SMALL_TABLE:
                lines = []
                for r_i in range(len(grid)):
                    if not any(filled[r_i]):
                        continue
                    cells = []
                    for c_i, v in enumerate(grid[r_i]):
                        f = forms.get((r_i, c_i))
                        if v is None and not f:
                            continue
                        s = show(v) if v is not None else f"[{f}, no cached value]"
                        if hr is not None and r_i > hr:
                            cells.append(f"{cols[c_i]}: {s}")
                        else:
                            cells.append(s)
                    sep = "; " if hr is not None and r_i > hr else " | "
                    hl = f" [highlighted {', '.join(fills[r_i])}]" if r_i in fills else ""
                    lines.append(f"row {r_i + 1}: " + sep.join(cells) + hl)
                if lines:
                    first = lines[0].split(":")[0][4:]
                    last = lines[-1].split(":")[0][4:]
                    loc = f"sheet {name} rows {first}-{last}" if first != last else f"sheet {name} row {first}"
                    out.blocks.append(Block("sheet", head + "\n" + "\n".join(lines), loc,
                                            fields=base_fields, tags=list(tags)))
                else:
                    out.blocks.append(Block("sheet", head + "\n(empty sheet)", f"sheet {name}",
                                            fields=base_fields, tags=list(tags)))
            else:
                sample = []
                for vals, ln in list(zip(table.rows, table.lines))[:5]:
                    parts = [f"{c}: {show(v)}" for c, v in zip(cols, vals) if v is not None]
                    sample.append(f"{ln}: " + "; ".join(parts))
                text = (head + "\n" + ("\n".join(title_lines) + "\n" if title_lines else "")
                        + f"{len(table.rows)} rows; columns: {', '.join(cols)}\nFirst rows:\n" + "\n".join(sample))
                out.blocks.append(Block("table_summary", text, f"sheet {name}", fields=base_fields, tags=list(tags)))

            if forms:
                fl = [f"{letters[c]}{r + 1}: {f}" + (" (no cached value)" if grid[r][c] is None else
                                                     f" = {show(grid[r][c])}")
                      for (r, c), f in sorted(forms.items()) if r < used_r and c < used_c]
                for k in range(0, len(fl), 200):
                    out.blocks.append(Block("formulas", f"Formulas on sheet {name}\n" + "\n".join(fl[k:k + 200]),
                                            f"sheet {name} formulas" + (f" part {k // 200 + 1}" if len(fl) > 200 else ""),
                                            fields={"sheet": name, "count": len(fl), "no_cached_value": len(no_cache)},
                                            tags=list(tags)))

            for row in sv.iter_rows(min_row=1, max_row=maxr, max_col=maxc):
                for cell in row:
                    cm = getattr(cell, "comment", None)
                    if cm is not None and (cm.text or "").strip():
                        out.blocks.append(Block("comment", cm.text.strip(), f"sheet {name} cell {cell.coordinate}",
                                                fields={"sheet": name, "cell": cell.coordinate, "author": cm.author},
                                                tags=["comment"] + tags))

            summary.append(f"Sheet {name}{' (' + state + ')' if state != 'visible' else ''}: {len(table.rows)} data rows, "
                           f"columns {', '.join(cols)}"
                           + (f"; header row {hr + 1}" if hr is not None else "")
                           + (f"; title: {' / '.join(title_lines)}" if title_lines else "")
                           + (f"; merged {', '.join(merges[:10])}" if merges else "")
                           + (f"; {len(forms)} formulas ({len(no_cache)} without cached value)" if forms else "")
                           + ".")
        props = {}
        p = wv.properties
        for k in ("title", "subject", "creator", "lastModifiedBy", "created", "modified", "description", "keywords"):
            v = getattr(p, k, None)
            if v:
                props[k] = v.isoformat(sep=" ") if isinstance(v, _dt.datetime) else str(v)
        out.blocks.insert(0, Block("table_summary", "\n".join(summary), "workbook",
                                   fields={"sheets": list(wv.sheetnames), "date1904": epoch1904, **props},
                                   tags=sorted(all_tags)))
        if props:
            out.blocks.append(Block("properties", kv_text(props), "document properties", fields=props))
        return out
