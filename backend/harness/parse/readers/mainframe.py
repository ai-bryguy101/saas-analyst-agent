"""Mainframe files: COBOL fixed records described by a copybook, and 132-column
print-to-file reports.

Readers:
  mainframe_records   fixed-length records (EBCDIC binary or ASCII text) decoded
                      with a sibling COBOL copybook (*.CPY). The layout comes from
                      the copybook, never from hard-coded offsets.
  mainframe_print_report  132-column spool reports split at form feeds.

Quirks handled (kept visible, never silently changed):
  * COMP-3 packed decimal and binary (COMP) numbers -> Python numbers.
  * Zoned decimal with overpunched signs ({ A-I = +0..9, } J-R = -0..9) in ASCII
    extracts, zone nibbles C/D/F in EBCDIC -> numbers, raw text kept in <FIELD>-RAW.
  * CYYMMDD dates -> ISO, raw kept in <FIELD>-RAW. C=0 with YY < 50 is the Y2K
    bug (1900 for 2000): repaired and flagged "y2k-date".
  * Values not in a field's 88-levels are kept and flagged.
  * Trailer records (an 88-level named *TRAILER*) are left out of the table and
    checked against the copybook's "X=RECORD COUNT" / "X=SUM OF Y" comments."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from harness.parse.readers.base import (Block, Parsed, ReadContext, ReadError, Reader,
                                        Table, reader)
from harness.parse.textcodec import decode

# ---------------------------------------------------------------- copybook parser


@dataclass
class Field:
    name: str
    level: int
    offset: int = 0
    length: int = 0
    kind: str = "X"            # X text, 9 zoned/display numeric, P packed, B binary, F float
    digits: int = 0
    scale: int = 0
    signed: bool = False
    pic: str = ""
    usage: str = "DISPLAY"
    filler: bool = False
    redefines: str | None = None
    occurs: int = 1
    conditions: list[tuple[str, list[str]]] = field(default_factory=list)   # 88-levels
    comments: list[str] = field(default_factory=list)
    children: list["Field"] = field(default_factory=list)


@dataclass
class Copybook:
    name: str                       # the 01-level record name
    fields: list[Field]             # elementary fields, flattened, with offsets
    length: int                     # record length in bytes
    comments: list[str]             # every comment line, in order
    notes: list[str]                # parser warnings

    def mentions(self, word: str) -> bool:
        return any(word in c.upper() for c in self.comments)


_STMT_END = re.compile(r"\.(?=\s|$)")
_USAGE = {"COMP-3": "P", "COMPUTATIONAL-3": "P", "PACKED-DECIMAL": "P",
          "COMP": "B", "COMPUTATIONAL": "B", "COMP-4": "B", "COMPUTATIONAL-4": "B",
          "COMP-5": "B", "COMPUTATIONAL-5": "B", "BINARY": "B",
          "COMP-1": "F", "COMPUTATIONAL-1": "F", "COMP-2": "F", "COMPUTATIONAL-2": "F",
          "DISPLAY": "9"}


def _expand_pic(pic: str) -> str:
    return re.sub(r"(.)\((\d+)\)", lambda m: m.group(1) * int(m.group(2)), pic.upper())


def _pic_shape(pic: str) -> tuple[str, int, int, bool, int]:
    """(kind, digits, scale, signed, display length) from a PICTURE string."""
    p = _expand_pic(pic)
    signed = p.startswith("S")
    body = p.lstrip("S")
    if re.fullmatch(r"[9VP]+", body):
        int_part, _, frac = body.partition("V")
        digits = int_part.count("9") + frac.count("9")
        return "9", digits, frac.count("9"), signed, digits
    # alphanumeric or edited picture: read as text of its display length
    length = len(body.replace("V", "").replace("P", ""))
    return "X", 0, 0, False, length


def parse_copybook(text: str) -> Copybook:
    comments: list[str] = []
    notes: list[str] = []
    code_parts: list[str] = []
    stmt_comments: list[tuple[int, str]] = []      # (statement index, comment)
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if len(line) > 6 and line[6] in "*/":
            c = line[7:72].strip().strip("*=-").strip()
            if c:
                comments.append(c)
                stmt_comments.append((len(_STMT_END.findall(" ".join(code_parts))), c))
            continue
        code = line[7:72] if len(line) > 7 else ""
        if code.strip():
            code_parts.append(code)
    code = " ".join(code_parts)
    stmts = [s.strip() for s in _STMT_END.split(code) if s.strip()]

    root: list[Field] = []
    stack: list[Field] = []
    last_elem: Field | None = None
    by_index: dict[int, Field] = {}
    for idx, s in enumerate(stmts):
        toks = re.findall(r"'[^']*'|\"[^\"]*\"|\S+", s)
        if not toks or not toks[0].isdigit():
            notes.append(f"copybook: skipped statement {s[:40]!r}")
            continue
        level = int(toks[0])
        name = toks[1] if len(toks) > 1 else "FILLER"
        if name.upper() in ("PIC", "PICTURE", "COMP-3", "VALUE"):
            name, rest = "FILLER", toks[1:]
        else:
            rest = toks[2:]
        if level == 88:
            vals: list[str] = []
            i = 0
            while i < len(rest):
                t = rest[i]
                if t.upper() in ("VALUE", "VALUES", "IS", "ARE", "THRU", "THROUGH"):
                    i += 1
                    continue
                vals.append(t.strip("'\""))
                i += 1
            if last_elem is not None:
                last_elem.conditions.append((name, vals))
            by_index[idx] = last_elem
            continue
        if level == 66:
            notes.append(f"copybook: 66-level RENAMES {name} ignored")
            continue
        f = Field(name=name.upper(), level=level, filler=name.upper() == "FILLER")
        i = 0
        while i < len(rest):
            t = rest[i].upper()
            if t in ("PIC", "PICTURE"):
                i += 1
                if i < len(rest) and rest[i].upper() == "IS":
                    i += 1
                f.pic = rest[i] if i < len(rest) else ""
            elif t == "USAGE" or t == "IS":
                pass
            elif t in _USAGE:
                f.usage = t
            elif t == "OCCURS":
                i += 1
                f.occurs = int(rest[i]) if i < len(rest) and rest[i].isdigit() else 1
            elif t == "REDEFINES":
                i += 1
                f.redefines = rest[i].upper() if i < len(rest) else None
            elif t == "SIGN":
                notes.append(f"copybook: SIGN clause on {f.name} not supported, read as trailing embedded sign")
            i += 1
        while stack and stack[-1].level >= level:
            stack.pop()
        (stack[-1].children if stack else root).append(f)
        stack.append(f)
        if f.pic:
            last_elem = f
        by_index[idx] = f

    # comments after a statement belong to the field that statement defined
    for n_done, c in stmt_comments:
        target = by_index.get(n_done - 1)
        if target is not None:
            target.comments.append(c)

    if not root:
        raise ReadError("copybook has no record definition")
    rec = root[0]
    if len(root) > 1:
        notes.append(f"copybook: {len(root)} 01-levels, using the first ({rec.name})")

    flat: list[Field] = []

    def size_of(f: Field) -> int:
        if f.pic:
            kind, digits, scale, signed, disp = _pic_shape(f.pic)
            u = _USAGE.get(f.usage, "9")
            if kind == "X" or u == "9":
                return disp
            if u == "P":
                return digits // 2 + 1
            if u == "B":
                return 2 if digits <= 4 else 4 if digits <= 9 else 8
            if u == "F":
                return 4 if f.usage.endswith("1") else 8
        if f.usage in ("COMP-1", "COMPUTATIONAL-1"):
            return 4
        if f.usage in ("COMP-2", "COMPUTATIONAL-2"):
            return 8
        total = 0
        for c in f.children:
            if c.redefines:
                continue
            total += size_of(c) * c.occurs
        return total

    def layout(f: Field, offset: int, suffix: str, emit: bool) -> int:
        for k in range(f.occurs):
            sfx = suffix + (f"({k + 1})" if f.occurs > 1 else "")
            if f.children:
                o = offset
                for c in f.children:
                    if c.redefines:
                        notes.append(f"copybook: {c.name} REDEFINES {c.redefines} left out")
                        layout(c, o, sfx, False)    # sized but not emitted
                        continue
                    o = layout(c, o, sfx, emit)
                offset = o
            else:
                kind, digits, scale, signed, _disp = _pic_shape(f.pic) if f.pic else ("X", 0, 0, False, 0)
                u = _USAGE.get(f.usage, "9")
                ef = Field(name=f.name + sfx, level=f.level, offset=offset, length=size_of(f),
                           kind=("X" if kind == "X" else ("9" if u == "9" else u)), digits=digits,
                           scale=scale, signed=signed, pic=f.pic, usage=f.usage, filler=f.filler,
                           conditions=f.conditions, comments=f.comments)
                if emit:
                    flat.append(ef)
                offset += ef.length
        return offset

    length = layout(rec, 0, "", True)
    return Copybook(name=rec.name, fields=flat, length=length, comments=comments, notes=notes)


_CPY_CACHE: dict[tuple[str, float], Copybook | None] = {}


def load_copybook(p: Path) -> Copybook | None:
    try:
        key = (str(p), p.stat().st_mtime)
    except OSError:
        return None
    if key not in _CPY_CACHE:
        try:
            text, _enc, _ = decode(p.read_bytes())
            _CPY_CACHE[key] = parse_copybook(text)
        except Exception:
            _CPY_CACHE[key] = None
    return _CPY_CACHE[key]


def find_copybook(path: str, ctx: ReadContext, reclen_ok) -> tuple[Path, Copybook] | None:
    """A sibling *.CPY whose record length passes `reclen_ok`. Ties go to the
    copybook whose name shares the longest prefix with the data file's name."""
    stem = Path(path).name.split(".")[0].upper()
    best = None
    for p in ctx.siblings(path, "*"):
        if p.suffix.upper() not in (".CPY", ".CBL", ".COPY") or not p.is_file():
            continue
        cb = load_copybook(p)
        if cb is None or cb.length <= 0 or not reclen_ok(cb.length):
            continue
        pre = len(_common_prefix(stem, p.stem.upper()))
        if best is None or pre > best[0]:
            best = (pre, p, cb)
    return (best[1], best[2]) if best else None


def _common_prefix(a: str, b: str) -> str:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


# ---------------------------------------------------------------- field decoding

_OVER_POS = {c: i for i, c in enumerate("{ABCDEFGHI")}
_OVER_NEG = {c: i for i, c in enumerate("}JKLMNOPQR")}


def unpack_comp3(b: bytes, scale: int):
    """COMP-3: two digits per byte, sign in the last nibble (C/F +, D/B -)."""
    nib = []
    for x in b:
        nib += [x >> 4, x & 0x0F]
    sign, digs = nib[-1], nib[:-1]
    if any(d > 9 for d in digs) or sign < 0x0A:
        raise ValueError(f"bad packed decimal {b.hex()}")
    n = int("".join(map(str, digs)) or "0")
    if sign in (0x0B, 0x0D):
        n = -n
    return _scaled(n, scale)


def _scaled(n: int, scale: int):
    return n if scale == 0 else round(n / 10 ** scale, scale)


def unzone(raw: bytes, ebcdic: bool, scale: int):
    """Zoned decimal with the sign in the last digit."""
    if ebcdic:
        digs = [x & 0x0F for x in raw]
        zone = raw[-1] >> 4
        if any(d > 9 for d in digs) or any((x >> 4) != 0xF for x in raw[:-1]):
            raise ValueError(f"bad zoned decimal {raw.hex()}")
        n = int("".join(map(str, digs)))
        return _scaled(-n if zone in (0x0B, 0x0D) else n, scale)
    s = raw.decode("latin-1").strip()
    if not s:
        raise ValueError("blank")
    last = s[-1]
    if last in _OVER_POS:
        s, neg = s[:-1] + str(_OVER_POS[last]), False
    elif last in _OVER_NEG:
        s, neg = s[:-1] + str(_OVER_NEG[last]), True
    else:
        neg = False
        if s[0] in "+-":
            neg, s = s[0] == "-", s[1:]
        elif s[-1] in "+-":
            neg, s = s[-1] == "-", s[:-1]
    if not s.isdigit():
        raise ValueError(f"bad zoned decimal {raw!r}")
    n = int(s)
    return _scaled(-n if neg else n, scale)


def cyymmdd(s: str) -> tuple[str | None, list[str]]:
    """'0991104' -> ('1999-11-04', []); '0000114' -> ('2000-01-14', ['y2k-date'])."""
    if not s.isdigit() or len(s) != 7:
        return None, ["bad-date"]
    if s == "0000000":
        return None, []
    c, yy, mm, dd = int(s[0]), int(s[1:3]), int(s[3:5]), int(s[5:7])
    tags = []
    year = 1900 + 100 * c + yy
    if c == 0 and yy < 50:
        year += 100
        tags.append("y2k-date")
    try:
        return date(year, mm, dd).isoformat(), tags
    except ValueError:
        return None, ["bad-date"]


def _is_cyymmdd(f: Field, cb: Copybook) -> bool:
    if f.kind != "9" or f.digits != 7 or f.scale or f.signed:
        return False
    named = any(w in f.name for w in ("DATE", "-DT", "-END", "-START"))
    return named and (cb.mentions("CYYMMDD") or any("CYYMMDD" in c.upper() for c in f.comments))


class RecordDecoder:
    """Turns raw records into rows, using one copybook."""

    def __init__(self, cb: Copybook, ebcdic: bool):
        self.cb = cb
        self.ebcdic = ebcdic
        self.codec = "cp037" if ebcdic else "latin-1"
        self.fields = [f for f in cb.fields if not f.filler]
        self.dates = {f.name for f in self.fields if _is_cyymmdd(f, cb)}
        self.zoned_num = {f.name for f in self.fields if f.kind == "9" and (f.signed or f.scale)
                          and f.name not in self.dates}
        cols: list[str] = []
        for f in self.fields:
            cols.append(f.name)
            if f.name in self.dates or f.name in self.zoned_num:
                cols.append(f.name + "-RAW")
            if f.conditions:
                cols.append(f.name + "-88")
        self.columns = cols + ["_flags"]

    def decode(self, rec: bytes) -> tuple[dict, list[str]]:
        row: dict = {}
        flags: list[str] = []
        for f in self.fields:
            raw = rec[f.offset:f.offset + f.length]
            if f.kind == "X":
                v = raw.decode(self.codec, errors="replace").rstrip(" \x00")
            elif f.kind == "P":
                try:
                    v = unpack_comp3(raw, f.scale)
                except ValueError:
                    v = None
                    flags.append(f"bad-packed:{f.name}={raw.hex()}")
            elif f.kind == "B":
                v = _scaled(int.from_bytes(raw, "big", signed=f.signed), f.scale)
            elif f.kind == "F":
                v = None
                flags.append(f"float-not-decoded:{f.name}={raw.hex()}")
            else:
                text = raw.decode(self.codec, errors="replace")
                if f.name in self.dates:
                    iso, t = cyymmdd(text)
                    row[f.name + "-RAW"] = text
                    v = iso
                    flags += [f"{x}:{f.name}" for x in t]
                elif f.name in self.zoned_num:
                    row[f.name + "-RAW"] = text
                    try:
                        v = unzone(raw, self.ebcdic, f.scale)
                    except ValueError:
                        v = None
                        flags.append(f"bad-number:{f.name}")
                else:
                    v = text            # unsigned whole numbers keep their digits (leading zeros matter)
                    if not text.strip().isdigit():
                        flags.append(f"not-numeric:{f.name}")
            row[f.name] = v
            if f.conditions:
                meaning = None
                for cname, vals in f.conditions:
                    if str(v) in vals or (isinstance(v, str) and v.strip() in vals):
                        meaning = cname
                        break
                row[f.name + "-88"] = meaning
                if meaning is None:
                    flags.append(f"not-in-88:{f.name}={v}")
        return row, flags

    def is_trailer(self, row: dict) -> bool:
        for f in self.fields:
            for cname, vals in f.conditions:
                if "TRAILER" in cname and str(row.get(f.name, "")).strip() in vals:
                    return True
        return False


def _trailer_checks(cb: Copybook, trailer: dict, rows: list[dict]) -> list[str]:
    """Check the trailer against copybook comments like 'INV-NO=RECORD COUNT'
    and 'INV-AMT=SUM OF INV-AMT'."""
    out = []
    text = " ".join(cb.comments).upper()
    for fname in re.findall(r"([A-Z0-9-]+)\s*=\s*RECORD COUNT", text):
        got = trailer.get(fname)
        try:
            ok = int(str(got)) == len(rows)
        except ValueError:
            ok = False
        out.append(f"trailer {fname}={got} vs {len(rows)} records: {'OK' if ok else 'MISMATCH'}")
    for fname, src in re.findall(r"([A-Z0-9-]+)\s*=\s*SUM OF ([A-Z0-9-]+)", text):
        got = trailer.get(fname)
        total = round(sum(r.get(src) or 0 for r in rows), 2)
        ok = isinstance(got, (int, float)) and abs(got - total) < 0.005
        out.append(f"trailer {fname}={got} vs sum of {src} {total}: {'OK' if ok else 'MISMATCH'}")
    return out


def _ascii_lines(data: bytes) -> list[bytes]:
    lines = data.split(b"\n")
    if lines and lines[-1] in (b"", b"\r", b"\x1a"):
        lines.pop()
    return [ln[:-1] if ln.endswith(b"\r") else ln for ln in lines]


@reader
class MainframeRecordsReader(Reader):
    name = "mainframe_records"
    version = 1
    types = ("ebcdic",)
    family = "legacy"

    def claims(self, path, data, sniffed, ctx):
        """ASCII fixed-width extract: every line has the length of a sibling
        copybook's record."""
        if sniffed != "text" or b"\x0c" in data[:20000]:
            return False
        lines = _ascii_lines(data[:200000])
        if len(data) <= 200000 and not lines:
            return False
        sample = [ln for ln in lines[:-1] if ln] if len(data) > 200000 else [ln for ln in lines if ln]
        if len(sample) < 2:
            return False
        n = len(sample[0])
        if n < 20 or any(len(ln) != n for ln in sample):
            return False
        return find_copybook(path, ctx, lambda L: L == n) is not None

    def read(self, data, path, ctx):
        out = Parsed()
        ebcdic = b"\n" not in data[:8000]
        if ebcdic:
            found = find_copybook(path, ctx, lambda L: len(data) % L == 0)
            if found is None:
                found = find_copybook(path, ctx, lambda L: len(data) >= L)
            records = None
        else:
            records = _ascii_lines(data)
            n = len(records[0]) if records else 0
            found = find_copybook(path, ctx, lambda L: L == n)
        if found is None:
            return self._no_copybook(data, path, ebcdic)
        cpath, cb = found
        out.notes += cb.notes
        if ebcdic:
            L = cb.length
            if len(data) % L:
                out.notes.append(f"{len(data) % L} bytes left over after {len(data) // L} records of {L} bytes")
            records = [data[i:i + L] for i in range(0, len(data) - L + 1, L)]
        dec = RecordDecoder(cb, ebcdic)
        table = Table(cb.name, list(dec.columns))
        rows: list[dict] = []
        trailers: list[tuple[int, dict]] = []
        flag_counts: dict[str, int] = {}
        bad_len = 0
        for i, rec in enumerate(records, start=1):
            if not ebcdic and len(rec) != cb.length:
                bad_len += 1
                rec = rec.ljust(cb.length)
            row, flags = dec.decode(rec)
            if dec.is_trailer(row):
                trailers.append((i, row))
                continue
            for fl in flags:
                key = fl if fl.startswith("not-in-88") else fl.split("=")[0]
                flag_counts[key] = flag_counts.get(key, 0) + 1
            row["_flags"] = ",".join(flags) or None
            rows.append(row)
            table.add([row.get(c) for c in dec.columns], f"{'record' if ebcdic else 'line'} {i}")
        if bad_len:
            out.notes.append(f"{bad_len} lines not {cb.length} bytes long (padded)")
        checks: list[str] = []
        for i, tr in trailers:
            checks += _trailer_checks(cb, tr, rows)
            out.notes.append(f"trailer record {i} left out of the table")
        out.notes += [c for c in checks if "MISMATCH" in c]
        for k, n in sorted(flag_counts.items()):
            out.notes.append(f"{n} rows flagged {k}")
        if trailers or flag_counts:
            table.tags += ["trailer-removed"] * bool(trailers) + sorted({k.split(":")[0] for k in flag_counts})
        out.tables.append(table)
        out.blocks.append(self._summary(path, cpath, cb, dec, ebcdic, len(rows), trailers, checks, flag_counts))
        return out

    def _summary(self, path, cpath, cb, dec, ebcdic, nrows, trailers, checks, flag_counts) -> Block:
        enc = "EBCDIC (cp037) binary, no line breaks" if ebcdic else "ASCII text, one record per line"
        lines = [f"{Path(path).name}: {enc}; fixed records of {cb.length} bytes decoded with copybook "
                 f"{cpath.name} (record {cb.name}). {nrows} data records."]
        cols = []
        for f in dec.fields:
            desc = f"{f.name} PIC {f.pic}" + (f" {f.usage}" if f.usage != "DISPLAY" else "")
            if f.name in dec.dates:
                desc += " (CYYMMDD date -> ISO)"
            if f.conditions:
                desc += " values " + ", ".join(f"{v}={n}" for n, vs in f.conditions for v in vs)
            cols.append(desc)
        lines.append("Columns: " + "; ".join(cols))
        for k, n in sorted(flag_counts.items()):
            if k.startswith("not-in-88:"):
                fname, _, val = k[10:].partition("=")
                lines.append(f"Quirk: {fname} value {val!r} is not in the copybook's 88-levels ({n} rows), kept as is")
            else:
                lines.append(f"Quirk: {n} rows {k}")
        for i, tr in trailers:
            lines.append(f"Trailer record {i}: " + ", ".join(f"{k}={v}" for k, v in tr.items()
                                                           if v not in (None, "") and not k.endswith(("-RAW", "-88"))))
        lines += checks
        if cb.comments:
            lines.append("Copybook notes: " + " | ".join(cb.comments))
        fields = {"copybook": cpath.name, "record": cb.name, "record_length": cb.length,
                  "rows": nrows, "columns": dec.columns, "encoding": "cp037" if ebcdic else "ascii",
                  "flags": flag_counts}
        return Block("table_summary", "\n".join(lines), "file", fields=fields,
                     tags=sorted({k.split(":")[0] for k in flag_counts}))

    def _no_copybook(self, data, path, ebcdic) -> Parsed:
        out = Parsed(notes=["no sibling copybook matches the record length; text only"])
        text = data.decode("cp037" if ebcdic else "latin-1", errors="replace")
        width = 80 if ebcdic else 0
        lines = [text[i:i + width] for i in range(0, len(text), width)] if width else text.splitlines()
        for k in range(0, len(lines), 60):
            chunk = "\n".join(ln.rstrip() for ln in lines[k:k + 60])
            out.blocks.append(Block("lines", chunk, f"records {k + 1}-{min(len(lines), k + 60)}",
                                    tags=["no-copybook"]))
        return out


# ---------------------------------------------------------------- 132-column print reports

_RULE = re.compile(r"^\s*([-=])\1{59,}\s*$")
_PIECE = re.compile(r"\S+(?: \S+)*")


def _looks_report(text: str) -> bool:
    if "\f" not in text:
        return False
    lines = text.splitlines()
    if not lines:
        return False
    widths = [len(ln.rstrip()) for ln in lines]
    if max(widths) > 140 or max(widths) < 80:
        return False
    rules = [i for i, ln in enumerate(lines) if _RULE.match(ln)]
    # a column header line just above a long rule of dashes
    return any(i > 0 and len(_PIECE.findall(lines[i - 1])) >= 3 for i in rules)


def _header_cols(line: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in re.finditer(r"\S+(?: \S+)*", line)]


def _pieces(line: str, starts: set[int]) -> list[tuple[str, int, int]]:
    """Runs of text split at 2+ spaces, and also at a single space that falls
    right before a header column's start (a full-width name touching the next
    column)."""
    out = []
    for m in _PIECE.finditer(line):
        s, e, txt = m.start(), m.end(), m.group(0)
        cut = s
        for k in range(s + 1, e):
            if k in starts and line[k - 1] == " ":
                out.append((line[cut:k - 1], cut, k - 1))
                cut = k
        out.append((line[cut:e], cut, e))
    return out


def _assign(pieces, cols) -> dict[str, str] | None:
    row: dict[str, str] = {}
    for txt, s, e in pieces:
        best, score = None, None
        for name, cs, ce in cols:
            ov = min(e, ce) - max(s, cs)
            sc = (ov > 0, ov, -abs(e - ce))
            if score is None or sc > score:
                best, score = name, sc
        if best in row:
            row[best] += " " + txt
        else:
            row[best] = txt
    return row


@reader
class PrintReportReader(Reader):
    name = "mainframe_print_report"
    version = 1
    types = ()
    family = "legacy"

    def claims(self, path, data, sniffed, ctx):
        if sniffed != "text" or b"\x0c" not in data[:20000]:
            return False
        text, _enc, _ = decode(data[:200000])
        return _looks_report(text)

    def read(self, data, path, ctx):
        text, enc, notes = decode(data)
        out = Parsed(notes=list(notes))
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        pieces_all = text.split("\f")
        cols: list[tuple[str, int, int]] | None = None
        header_sig: list[str] = []
        detail: Table | None = None
        totals = Table("totals", [])
        n_sub = 0
        last_key = None
        line_no = 1
        pages: list[str] = []
        pno = 0
        for page in pieces_all:
            if not page.strip():
                line_no += page.count("\n")
                continue
            pno += 1
            pages.append(page)
            out.blocks.append(Block("page", page.strip("\n").rstrip(), f"page {pno}", fields={"page": pno}))
            plines = page.split("\n")
            # page header: everything up to the first rule line
            rule_at = next((i for i, ln in enumerate(plines) if _RULE.match(ln) and ln.strip()[0] == "-"), None)
            start = 0
            if rule_at is not None and rule_at > 0:
                hdr = plines[rule_at - 1]
                if cols is None:
                    cols = _header_cols(hdr)
                    header_sig = [ln.strip() for ln in plines[:rule_at] if ln.strip()]
                    detail = Table("detail", [c[0] for c in cols])
                    totals.columns = ["label", "for " + cols[0][0]] + [c[0] for c in cols]
                start = rule_at + 1
            for k, ln in enumerate(plines):
                ln_no = line_no + k
                if k < start or not ln.strip() or cols is None or _RULE.match(ln):
                    continue
                starts = {c[1] for c in cols}
                pieces = _pieces(ln.rstrip(), starts)
                first_col = cols[0]
                stripped = ln.strip()
                if "TOTAL" in stripped and stripped.startswith("*"):
                    label = _PIECE.match(stripped).group(0)
                    rest = [p for p in pieces if p[0] != label and not p[0].startswith("*")]
                    row = _assign(rest, cols)
                    owner = last_key if label.startswith("** ") else None
                    totals.add([label, owner] + [row.get(c[0]) for c in cols], f"page {pno} line {ln_no}")
                    if stripped.startswith("** ") or stripped.startswith("**C"):
                        n_sub += 1
                    continue
                if not pieces or pieces[0][1] >= first_col[2]:
                    out.notes.append(f"page {pno} line {ln_no}: unrecognised line kept in page text only: {stripped[:60]!r}")
                    continue
                if stripped.upper().startswith("END OF REPORT"):
                    continue
                row = _assign(pieces, cols)
                last_key = row.get(cols[0][0])
                detail.add([row.get(c[0]) for c in cols], f"page {pno} line {ln_no}")
            line_no += page.count("\n")
        if detail is not None:
            out.tables.append(detail)
            keep = [0, 1] + [j for j in range(2, len(totals.columns)) if any(r[j] for r in totals.rows)]
            totals.columns = [totals.columns[j] for j in keep]
            totals.rows = [[r[j] for j in keep] for r in totals.rows]
            if totals.rows:
                totals.tags.append("subtotals")
                out.tables.append(totals)
            out.notes.append(f"{n_sub} customer subtotal lines and {len(totals.rows) - n_sub} report total lines "
                             f"kept out of the detail table (in table 'totals')")
            summ = [f"{Path(path).name}: 132-column print report, {len(pages)} pages split at form feeds; "
                    f"page header repeats on every page: " + " / ".join(header_sig[:2]),
                    f"Detail table: {len(detail.rows)} lines, columns: {', '.join(detail.columns)}.",
                    f"Subtotal lines ({n_sub}) and report totals are in table 'totals', not in the detail table "
                    f"(summing the detail table does not double count)."]
            for r, loc in zip(totals.rows, totals.lines):
                if not str(r[0]).startswith("** "):
                    summ.append(f"{r[0]} ({loc}): " + ", ".join(f"{c}={v}" for c, v in zip(totals.columns[2:], r[2:]) if v))
            out.blocks.insert(0, Block("table_summary", "\n".join(summ), "file",
                                       fields={"pages": len(pages), "detail_rows": len(detail.rows),
                                               "subtotal_lines": n_sub, "columns": detail.columns}))
        else:
            out.notes.append("no column header found; pages only")
        return out


__all__ = ["parse_copybook", "unpack_comp3", "unzone", "cyymmdd", "Copybook", "Field",
           "MainframeRecordsReader", "PrintReportReader"]
