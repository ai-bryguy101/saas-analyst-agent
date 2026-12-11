"""The reader contract and the router that picks one reader per file.

A reader is a small class:
    @reader
    class CsvReader(Reader):
        name = "csv"          # stored per file in the files table
        version = 1           # raise it after a fix: only this type re-parses
        types = ("csv",)      # sniffed types it reads (see sniff.py)
        def read(self, data, path, ctx) -> Parsed: ...

Some formats have no magic bytes (EBCDIC records, protobuf streams, fixed
width text). Their readers also look at the file's neighbours, for example a
COBOL copybook or a .proto file in the same folder, through `claims()`. A claim
must still check the bytes; a name alone never picks a binary reader."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from harness.parse.model import Block, Parsed, ReadError, Table

READERS: list["Reader"] = []


def reader(cls):
    """Class decorator: register one instance of a reader."""
    inst = cls()
    for r in READERS:
        if r.name == inst.name:
            raise ValueError(f"reader {inst.name!r} registered twice")
    READERS.append(inst)
    return cls


@dataclass
class ReadContext:
    """What a reader may use besides the file's own bytes."""
    root: Path                                 # repo root; siblings via root / path
    route: Callable[[bytes, str], tuple[Parsed, str, str]] | None = None   # nested files
    images: object | None = None               # harness.parse.vision.ImageReader
    depth: int = 0                             # nesting depth (zip in zip, mail attachment)
    notes: list[str] = field(default_factory=list)

    def sibling(self, path: str, name: str) -> Path | None:
        p = (self.root / path).parent / name
        return p if p.is_file() else None

    def siblings(self, path: str, pattern: str) -> list[Path]:
        return sorted((self.root / path).parent.glob(pattern))


class Reader:
    name: str = ""
    version: int = 1
    types: tuple[str, ...] = ()
    family: str = ""            # human label for reports: "office", "mainframe", ...

    def claims(self, path: str, data: bytes, sniffed: str, ctx: ReadContext) -> bool:
        """True to take a file the sniffer could not name (checked first)."""
        return False

    def read(self, data: bytes, path: str, ctx: ReadContext) -> Parsed:
        raise NotImplementedError


def load_readers() -> list[Reader]:
    """Import every reader module so its @reader line runs."""
    import importlib
    import pkgutil

    import harness.parse.readers as pkg
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name not in ("base",):
            importlib.import_module(f"{pkg.__name__}.{mod.name}")
    return READERS


def pick(path: str, data: bytes, sniffed: str, ctx: ReadContext) -> Reader | None:
    load_readers()
    for r in READERS:
        try:
            if r.claims(path, data, sniffed, ctx):
                return r
        except Exception:          # a claim must never stop the run
            continue
    for r in READERS:
        if sniffed in r.types:
            return r
    return None


# ---- helpers readers share -------------------------------------------------

def line_blocks(text: str, kind: str = "lines", size: int = 60, start_line: int = 1,
                tags: list[str] | None = None, prefix: str = "") -> list[Block]:
    """Cut plain text into blocks of about `size` lines, breaking at blank lines
    when one is near, so a paragraph is not split. Locator: "lines a-b"."""
    lines = text.splitlines()
    out: list[Block] = []
    i = 0
    while i < len(lines):
        j = min(len(lines), i + size)
        if j < len(lines):
            for k in range(j, max(i + size // 2, i + 1), -1):
                if not lines[k - 1].strip():
                    j = k
                    break
        chunk = "\n".join(lines[i:j]).strip("\n")
        if chunk.strip():
            a, b = start_line + i, start_line + j - 1
            loc = f"{prefix}line {a}" if a == b else f"{prefix}lines {a}-{b}"
            out.append(Block(kind, chunk, loc, tags=list(tags or [])))
        i = j
    return out


def flatten(obj, prefix: str = "", out: dict | None = None, max_depth: int = 50) -> dict:
    """{"a": {"b": 1}, "c": [2, 3]} -> {"a.b": 1, "c[0]": 2, "c[1]": 3}."""
    out = {} if out is None else out
    if max_depth <= 0:
        out[prefix or "value"] = "…(nested deeper than 50 levels)"
        return out
    if isinstance(obj, dict):
        if not obj and prefix:
            out[prefix] = {}
        for k, v in obj.items():
            flatten(v, f"{prefix}.{k}" if prefix else str(k), out, max_depth - 1)
    elif isinstance(obj, list):
        if not obj and prefix:
            out[prefix] = []
        for i, v in enumerate(obj):
            flatten(v, f"{prefix}[{i}]", out, max_depth - 1)
    else:
        out[prefix or "value"] = obj
    return out


def kv_text(fields: dict, skip_empty: bool = True) -> str:
    """Render fields as "key: value" lines, the searchable text of a record."""
    lines = []
    for k, v in fields.items():
        if skip_empty and (v is None or v == ""):
            continue
        lines.append(f"{k}: {v}")
    return "\n".join(lines)


def table_from_records(name: str, records: list[dict], lines: list) -> Table:
    """Records with possibly different keys -> one table with the union of keys."""
    cols: list[str] = []
    seen = set()
    for r in records:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    t = Table(name, cols)
    for r, ln in zip(records, lines):
        t.add([r.get(c) for c in cols], ln)
    return t


__all__ = ["Block", "Parsed", "ReadContext", "ReadError", "Reader", "Table",
           "flatten", "kv_text", "line_blocks", "load_readers", "pick", "reader",
           "table_from_records"]
