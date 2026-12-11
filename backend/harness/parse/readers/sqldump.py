"""MySQL dumps (mysqldump output): CREATE TABLE column lists and
INSERT INTO ... VALUES (...),(...) tuples, parsed with one token regex per
statement (no per-row backtracking).

Output: one Table per SQL table (lines = the dump line of the INSERT), a
table_summary Block per table, and comment Blocks for the dump's comments.

Values keep the dump's text: numbers stay as written ("27.9", "0.00"), NULL
becomes None, strings are unescaped. Quirks:
  * The file is read in the charset of its SET NAMES line (latin1 = cp1252 in
    MySQL). Text that was UTF-8 stored in a latin1 column shows up as mojibake
    ("CafÃ©"): repaired per value with textcodec.fix_mojibake. "â??" (the
    three bytes of a UTF-8 right quote after a lossy latin1 round trip) is
    repaired to "’" and flagged lossy. Originals go to `_raw` (JSON).
  * '0000-00-00' zero dates are kept as written and flagged "zero-date"."""
from __future__ import annotations

import json
import re
from pathlib import Path

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, reader
from harness.parse.textcodec import fix_mojibake

_TOKEN = re.compile(r"""'[^'\\]*(?:(?:\\.|'')[^'\\]*)*'|NULL\b|0x[0-9A-Fa-f]+|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[(),]|[^\s(),']+""")
_ESC = {"0": "\0", "'": "'", '"': '"', "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a", "\\": "\\",
        "%": "\\%", "_": "\\_"}
_ESC_RE = re.compile(r"\\(.)|''", re.S)
_INSERT = re.compile(r"^\s*(INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+`?([^`\s(]+)`?\s*(\(([^)]*)\))?\s*VALUES\s*", re.I)
_CREATE = re.compile(r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?([^`\s(]+)`?\s*\(", re.I)
_COLDEF = re.compile(r"^\s*`([^`]+)`\s+(.+?),?\s*$")
_COMMENT = re.compile(r"COMMENT\s+'((?:[^'\\]|\\.|'')*)'", re.I)
_CHARSETS = {"latin1": "cp1252", "utf8": "utf-8", "utf8mb4": "utf-8", "cp1250": "cp1250", "ascii": "ascii"}
_ZERO_DATE = re.compile(r"^0000-00-00")


def _unescape(s: str) -> str:
    return _ESC_RE.sub(lambda m: "'" if m.group(0) == "''" else _ESC.get(m.group(1), m.group(1)), s)


def parse_values(text: str) -> list[list]:
    """'(1,'a',NULL),(2,'b\\'c',3.5)' -> [['1', 'a', None], ['2', "b'c", '3.5']]"""
    rows: list[list] = []
    cur: list | None = None
    for m in _TOKEN.finditer(text):
        t = m.group(0)
        if t == "(":
            cur = []
        elif t == ")":
            if cur is not None:
                rows.append(cur)
            cur = None
        elif t == ",":
            continue
        elif cur is None:
            if t == ";":
                break
            continue
        elif t[0] == "'":
            cur.append(_unescape(t[1:-1]))
        elif t.upper() == "NULL":
            cur.append(None)
        else:
            cur.append(t)
    return rows


def _decode_dump(data: bytes) -> tuple[str, str]:
    """Decode in the charset of the dump's SET NAMES line. MySQL's latin1 is
    cp1252; the 5 bytes cp1252 leaves undefined pass through as latin-1."""
    head = data[:20000].decode("ascii", errors="replace")
    m = re.search(r"SET NAMES (\w+)", head)
    cs = m.group(1).lower() if m else ""
    codec = _CHARSETS.get(cs)
    if codec is None:
        try:
            return data.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            codec, cs = "cp1252", "unknown"
    if codec == "cp1252":
        try:
            return data.decode("cp1252"), f"{cs} (cp1252)"
        except UnicodeDecodeError:
            text = "".join(bytes([x]).decode("cp1252", errors="ignore") or chr(x) for x in data) \
                if len(data) < 1_000_000 else data.decode("latin-1")
            return text, f"{cs} (cp1252, undefined bytes as latin-1)"
    return data.decode(codec, errors="replace"), cs


def _repair(v: str) -> tuple[str, str | None]:
    """Returns (value, flag) where flag says what was repaired."""
    if not v or v.isascii():
        return v, None
    fixed, did = fix_mojibake(v)
    if did:
        return fixed, "mojibake-repaired"
    if "â??" in v or "â?" in v:
        return v.replace("â??", "’").replace("â?", "’"), "mojibake-lossy-repair"
    return v, None


@reader
class MysqlDumpReader(Reader):
    name = "mysql_dump"
    version = 1
    types = ("sql_dump",)
    family = "legacy"

    def read(self, data, path, ctx):
        text, enc = _decode_dump(data)
        out = Parsed()
        lines = text.split("\n")
        schemas: dict[str, dict] = {}
        tables: dict[str, Table] = {}
        stats: dict[str, dict] = {}
        comment_buf: list[tuple[int, str]] = []

        def flush_comments():
            if comment_buf:
                a, b = comment_buf[0][0], comment_buf[-1][0]
                body = "\n".join(c for _, c in comment_buf).strip()
                if body.strip("-").strip():
                    out.blocks.append(Block("comment", body, f"line {a}" if a == b else f"lines {a}-{b}"))
                comment_buf.clear()

        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            ln_no = i + 1
            s = line.strip()
            if s.startswith("--") or s.startswith("#"):
                comment_buf.append((ln_no, s.lstrip("-# ").rstrip()))
                i += 1
                continue
            if not s:
                i += 1
                continue
            flush_comments()
            m = _CREATE.match(line)
            if m:
                tname = m.group(1)
                cols, ctypes, ccomments, opts = [], {}, {}, ""
                j = i + 1
                while j < n and not lines[j].lstrip().startswith(")"):
                    cm = _COLDEF.match(lines[j])
                    if cm:
                        cname, rest = cm.group(1), cm.group(2)
                        cols.append(cname)
                        ctypes[cname] = rest.split()[0]
                        k = _COMMENT.search(rest)
                        if k:
                            ccomments[cname] = _unescape(k.group(1))
                    j += 1
                if j < n:
                    opts = lines[j].strip().lstrip(")").rstrip(";").strip()
                schemas[tname] = {"columns": cols, "types": ctypes, "comments": ccomments,
                                  "options": opts, "line": ln_no}
                i = j + 1
                continue
            m = _INSERT.match(line)
            if m:
                tname = m.group(2)
                # a statement normally sits on one line; join lines until the closing ';'
                stmt = line
                j = i
                while not stmt.rstrip().endswith(";") and j + 1 < n:
                    j += 1
                    stmt += "\n" + lines[j]
                m2 = _INSERT.match(stmt)
                body = stmt[m2.end():]
                collist = [c.strip().strip("`") for c in m2.group(4).split(",")] if m2.group(4) else None
                self._add_rows(tname, collist, parse_values(body), ln_no, schemas, tables, stats, out)
                i = j + 1
                continue
            i += 1
        flush_comments()
        if not tables and not schemas:
            raise ReadError("sql dump: no CREATE TABLE or INSERT statements")
        for tname, sc in schemas.items():
            if tname not in tables:
                tables[tname] = Table(tname, sc["columns"] + ["_flags", "_raw"])
                stats[tname] = {"zero": {}, "moji": 0, "lossy": 0, "bad_width": 0}
        for tname, t in tables.items():
            st = stats[tname]
            sc = schemas.get(tname, {})
            summ = [f"{Path(path).name}: MySQL dump table `{tname}`, {len(t.rows)} rows, read as {enc}."]
            if sc:
                summ.append("Columns: " + ", ".join(
                    f"{c} {sc['types'].get(c, '')}" + (f" ('{sc['comments'][c]}')" if c in sc["comments"] else "")
                    for c in sc["columns"]))
                if sc["options"]:
                    summ.append("Table options: " + sc["options"])
            for c, k in st["zero"].items():
                summ.append(f"Quirk: {k} rows have zero date '0000-00-00' in {c} (kept as written, flagged zero-date)")
                out.notes.append(f"`{tname}`: {k} zero dates in {c}")
            if st["moji"]:
                summ.append(f"Quirk: {st['moji']} values were double-encoded UTF-8 (mojibake) and repaired")
                out.notes.append(f"`{tname}`: repaired {st['moji']} mojibake values (originals in _raw)")
            if st["lossy"]:
                summ.append(f"Quirk: {st['lossy']} values had a lossy mojibake 'â??' repaired to '’'")
                out.notes.append(f"`{tname}`: {st['lossy']} lossy mojibake values ('â??' -> '’'), originals in _raw")
            if st["bad_width"]:
                out.notes.append(f"`{tname}`: {st['bad_width']} rows with a different value count than the column list")
            tags = (["zero-date"] if st["zero"] else []) + (["mojibake-repaired"] if st["moji"] or st["lossy"] else [])
            t.tags += tags
            out.tables.append(t)
            out.blocks.append(Block("table_summary", "\n".join(summ), f"table {tname}",
                                    fields={"table": tname, "rows": len(t.rows), "columns": sc.get("columns", []),
                                            "column_comments": sc.get("comments", {})}, tags=tags))
        return out

    def _add_rows(self, tname, collist, rows, ln_no, schemas, tables, stats, out):
        sc = schemas.get(tname)
        cols = collist or (sc["columns"] if sc else None)
        if cols is None:
            width = max((len(r) for r in rows), default=0)
            cols = [f"col{k + 1}" for k in range(width)]
            out.notes.append(f"`{tname}`: INSERT without CREATE TABLE; columns numbered")
        if tname not in tables:
            tables[tname] = Table(tname, list(cols) + ["_flags", "_raw"])
            stats[tname] = {"zero": {}, "moji": 0, "lossy": 0, "bad_width": 0}
        t, st = tables[tname], stats[tname]
        types = sc["types"] if sc else {}
        date_cols = {k for k, c in enumerate(cols) if types.get(c, "").lower().startswith(("date", "timestamp"))}
        pos = {c: t.columns.index(c) for c in cols if c in t.columns}
        width = len(t.columns)
        for r in rows:
            if len(r) != len(cols):
                st["bad_width"] += 1
            flags: list[str] = []
            raw: dict = {}
            vals = [None] * width
            for k, v in enumerate(r[:len(cols)]):
                c = cols[k]
                if isinstance(v, str):
                    if k in date_cols or (len(v) >= 10 and v[:4] == "0000"):
                        if _ZERO_DATE.match(v):
                            flags.append(f"zero-date:{c}")
                            st["zero"][c] = st["zero"].get(c, 0) + 1
                    elif not v.isascii():
                        nv, fl = _repair(v)
                        if fl:
                            raw[c] = v
                            flags.append(f"{fl}:{c}")
                            st["moji" if fl == "mojibake-repaired" else "lossy"] += 1
                            v = nv
                if c in pos:
                    vals[pos[c]] = v
            vals[-2] = ",".join(flags) or None
            vals[-1] = json.dumps(raw, ensure_ascii=False) if raw else None
            t.add(vals, f"line {ln_no}")
