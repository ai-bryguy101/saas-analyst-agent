"""dBase III / FoxBase .dbf tables, read from the header's field descriptors
(no dbfread). Rows flagged deleted ('*') are still in the file: they are kept,
with `_deleted` = True, and counted in the notes."""
from __future__ import annotations

import struct
from datetime import date
from pathlib import Path

from harness.parse.readers.base import Block, Parsed, ReadError, Reader, Table, reader

# language driver id (header byte 29) -> codec
_LDID = {0x01: "cp437", 0x02: "cp850", 0x03: "cp1252", 0x57: "cp1252", 0x58: "cp1252",
         0x59: "cp1252", 0x64: "cp852", 0x65: "cp866", 0x66: "cp865", 0x7D: "cp1255",
         0x7E: "cp1256", 0xC8: "cp1250", 0xC9: "cp1251", 0xCA: "cp1254", 0xCB: "cp1253"}
_VERSIONS = {0x03: "dBase III", 0x83: "dBase III with memo", 0x8B: "dBase IV with memo",
             0xF5: "FoxPro with memo", 0x30: "Visual FoxPro"}


def parse_header(data: bytes) -> tuple[dict, list[tuple[str, str, int, int]]]:
    if len(data) < 33:
        raise ReadError("dbf: file shorter than a header")
    ver, yy, mm, dd, nrec, hlen, rlen = struct.unpack("<BBBBIHH", data[:12])
    fields = []
    pos = 32
    while pos + 32 <= len(data) and data[pos] != 0x0D:
        d = data[pos:pos + 32]
        name = d[:11].split(b"\x00")[0].decode("ascii", errors="replace").strip()
        ftype = chr(d[11])
        flen, fdec = d[16], d[17]
        if ftype == "C" and fdec:            # Clipper/Fox: long character fields use the decimal byte
            flen += 256 * fdec
            fdec = 0
        fields.append((name, ftype, flen, fdec))
        pos += 32
    if pos >= len(data):
        raise ReadError("dbf: field descriptors never end (no 0x0D)")
    year = 1900 + yy
    if year < 1980:
        year += 100          # some writers store years after 1999 as 100+
    hdr = {"version": ver, "version_name": _VERSIONS.get(ver, f"0x{ver:02x}"), "last_update": None,
           "records": nrec, "header_len": hlen, "record_len": rlen, "ldid": data[29]}
    try:
        hdr["last_update"] = date(year, mm, dd).isoformat()
    except ValueError:
        pass
    if 1 + sum(f[2] for f in fields) != rlen:
        raise ReadError(f"dbf: record length {rlen} != 1 + sum of field lengths {1 + sum(f[2] for f in fields)}")
    return hdr, fields


def _value(raw: bytes, ftype: str, dec: int, codec: str, flags: list[str], name: str):
    if ftype in ("C", "V"):
        return raw.decode(codec, errors="replace").rstrip(" \x00")
    s = raw.decode("ascii", errors="replace").strip(" \x00")
    if ftype in ("N", "F"):
        if not s:
            return None
        try:
            return round(float(s), dec) if dec else int(s)
        except ValueError:
            try:
                return float(s)
            except ValueError:
                flags.append(f"bad-number:{name}")
                return s
    if ftype == "D":
        if not s or s == "00000000":
            return None
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        except ValueError:
            flags.append(f"bad-date:{name}")
            return s
    if ftype == "L":
        if s in ("T", "t", "Y", "y"):
            return True
        if s in ("F", "f", "N", "n"):
            return False
        flags.append(f"logical-unknown:{name}")      # '?' or blank: never set
        return None
    if ftype == "M":
        return s or None                              # block number in the .DBT memo file
    flags.append(f"type-{ftype}-as-text:{name}")
    return raw.decode(codec, errors="replace").strip()


@reader
class DbaseReader(Reader):
    name = "dbase"
    version = 1
    types = ("dbf",)
    family = "legacy"

    def read(self, data, path, ctx):
        hdr, fields = parse_header(data)
        out = Parsed()
        codec = _LDID.get(hdr["ldid"])
        if codec is None:
            codec = "cp437"
            out.notes.append(f"no code page in header (language driver 0x{hdr['ldid']:02x}); read as cp437 (DOS dBase)")
        hl, rl = hdr["header_len"], hdr["record_len"]
        avail = max(0, len(data) - hl)
        nrec = hdr["records"]
        if nrec * rl > avail:
            out.notes.append(f"header says {nrec} records but the file holds {avail // rl}")
            nrec = avail // rl
        tail = data[hl + nrec * rl:]
        if tail and tail not in (b"\x1a", b"") and len(tail) >= rl:
            out.notes.append(f"{len(tail)} bytes after the last counted record (header record count may be stale)")
        names = [f[0] for f in fields]
        table = Table(Path(path).stem.upper(), names + ["_deleted", "_flags"])
        n_del = 0
        flag_counts: dict[str, int] = {}
        for i in range(nrec):
            rec = data[hl + i * rl: hl + (i + 1) * rl]
            mark = rec[:1]
            deleted = mark == b"*"
            if mark not in (b"*", b" "):
                flag_counts["odd-delete-flag"] = flag_counts.get("odd-delete-flag", 0) + 1
            n_del += deleted
            flags: list[str] = []
            pos = 1
            row = []
            for name, ftype, flen, fdec in fields:
                row.append(_value(rec[pos:pos + flen], ftype, fdec, codec, flags, name))
                pos += flen
            if deleted:
                flags.insert(0, "deleted")
            for fl in flags:
                flag_counts[fl] = flag_counts.get(fl, 0) + 1
            table.add(row + [deleted, ",".join(flags) or None], f"record {i + 1}")
        if n_del:
            table.tags.append("deleted-rows-kept")
            out.notes.append(f"{n_del} rows flagged deleted ('*') kept with _deleted = true")
        for k, n in sorted(flag_counts.items()):
            if k != "deleted":
                out.notes.append(f"{n} rows flagged {k}")
        out.tables.append(table)
        desc = ", ".join(f"{n} {t}({l}{',' + str(d) if d else ''})" for n, t, l, d in fields)
        lines = [f"{Path(path).name}: {hdr['version_name']} table, last updated {hdr['last_update']}, "
                 f"{nrec} records ({n_del} marked deleted but kept), code page {codec}.",
                 f"Columns: {desc}."]
        lines += [f"Quirk: {n} rows {k}" for k, n in sorted(flag_counts.items()) if k != "deleted"]
        if any(f[1] == "M" for f in fields):
            lines.append("Memo fields hold block numbers in a .DBT file, not the text.")
        out.blocks.append(Block("table_summary", "\n".join(lines), "file",
                                fields={"columns": names, "rows": nrec, "deleted": n_del,
                                        "last_update": hdr["last_update"], "codepage": codec},
                                tags=["deleted-rows-kept"] if n_del else []))
        return out
