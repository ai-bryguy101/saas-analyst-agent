"""Where parsed files go (spec 003): one SQLite file per parser setup.

    files          one row per raw file: path, SHA-256, size, sniffed type,
                   reader name and version, status, counts, notes, error
    blocks         every labeled block: path, seq, kind, text, locator,
                   fields (JSON), tags (JSON)
    tables_index   which t_* table holds which file's table, and its columns
    t_<name>       one table per source table: source_file, source_line, then
                   the source's own columns, values as written (TEXT)
    code_checks    IDs read from images that differ from structured records

SQLite keeps step 1 runnable on any laptop with no server. Loading these rows
into Postgres (ADR-0004) is a later step; the shape stays the same."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from harness.parse.model import Parsed

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, size INTEGER NOT NULL, sniffed TEXT,
  reader TEXT, reader_version INTEGER, status TEXT NOT NULL CHECK (status IN ('parsed','failed','skipped')),
  blocks INTEGER NOT NULL DEFAULT 0, tables INTEGER NOT NULL DEFAULT 0, rows INTEGER NOT NULL DEFAULT 0,
  notes TEXT, error TEXT, cost_usd REAL NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
  parsed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blocks (
  id INTEGER PRIMARY KEY, path TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, locator TEXT NOT NULL, fields TEXT, tags TEXT);
CREATE INDEX IF NOT EXISTS blocks_by_path ON blocks(path);
CREATE TABLE IF NOT EXISTS tables_index (
  table_name TEXT PRIMARY KEY, path TEXT NOT NULL, source_table TEXT NOT NULL,
  columns TEXT NOT NULL, rows INTEGER NOT NULL, types TEXT, family TEXT);
CREATE INDEX IF NOT EXISTS tables_by_path ON tables_index(path);
CREATE TABLE IF NOT EXISTS code_checks (
  path TEXT NOT NULL, locator TEXT NOT NULL, read_value TEXT NOT NULL, records_value TEXT NOT NULL,
  records_in TEXT NOT NULL, verdict TEXT NOT NULL);
"""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _slug(s: str, n: int) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:n]


def table_name(path: str, source_table: str) -> str:
    base = path.removeprefix("data/raw/")
    h = hashlib.sha1(f"{path}\0{source_table}".encode()).hexdigest()[:6]
    return f"t_{_slug(base, 40)}__{_slug(source_table, 20)}_{h}"


def cell(v):
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def _cols(columns: list[str]) -> list[str]:
    out, seen = [], {"source_file", "source_line"}
    for i, c in enumerate(columns):
        c = (str(c).strip() or f"column_{i + 1}")[:120]
        base, n = c, 2
        while c.lower() in seen:
            c = f"{base} ({n})"
            n += 1
        seen.add(c.lower())
        out.append(c)
    return out


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class ParseStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(tables_index)")}
        for col in ("types", "family"):          # stores made before step 2
            if col not in have:
                self.db.execute(f"ALTER TABLE tables_index ADD COLUMN {col} TEXT")

    def known(self) -> dict[str, tuple]:
        return {r[0]: r[1:] for r in self.db.execute(
            "SELECT path, sha256, reader, reader_version, status FROM files")}

    def drop(self, path: str) -> None:
        for (t,) in self.db.execute("SELECT table_name FROM tables_index WHERE path=?", (path,)).fetchall():
            self.db.execute(f"DROP TABLE IF EXISTS {q(t)}")
        for tbl in ("blocks", "tables_index", "code_checks", "files"):
            self.db.execute(f"DELETE FROM {tbl} WHERE path=?", (path,))

    def save(self, path: str, digest: str, size: int, sniffed: str, reader: str, version: int,
             status: str, parsed: Parsed | None, error: str | None, seconds: float) -> dict:
        self.drop(path)
        nb = nt = nr = 0
        if parsed is not None:
            self.db.executemany(
                "INSERT INTO blocks (path, seq, kind, text, locator, fields, tags) VALUES (?,?,?,?,?,?,?)",
                [(path, i, b.kind, b.text or "", b.locator,
                  json.dumps(b.fields, ensure_ascii=False, default=str) if b.fields else None,
                  json.dumps(b.tags) if b.tags else None) for i, b in enumerate(parsed.blocks)])
            nb = len(parsed.blocks)
            used: set[str] = set()
            for t in parsed.tables:
                name = table_name(path, t.name)
                while name in used:
                    name += "_"
                used.add(name)
                cols = _cols(t.columns)
                self.db.execute(f"CREATE TABLE {q(name)} (source_file TEXT NOT NULL, source_line TEXT NOT NULL, "
                                + ", ".join(f"{q(c)} TEXT" for c in cols) + ")")
                width = len(cols)
                rows = []
                for vals, line in zip(t.rows, t.lines):
                    vals = [cell(v) for v in list(vals)[:width]]
                    vals += [None] * (width - len(vals))
                    rows.append([path, line, *vals])
                if rows:
                    self.db.executemany(f"INSERT INTO {q(name)} VALUES ({', '.join('?' * (width + 2))})", rows)
                types = [t.types.get(c, "text") for c in t.columns][:width]
                types += ["text"] * (width - len(types))
                self.db.execute("INSERT INTO tables_index (table_name, path, source_table, columns, rows, "
                                "types, family) VALUES (?,?,?,?,?,?,?)",
                                (name, path, t.name, json.dumps(cols, ensure_ascii=False), len(rows),
                                 json.dumps(types) if any(x != "text" for x in types) else None,
                                 t.family or None))
                nt += 1
                nr += len(rows)
        notes = parsed.notes if parsed is not None else []
        self.db.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (path, digest, size, sniffed, reader, version, status, nb, nt, nr,
                         json.dumps(notes, ensure_ascii=False) if notes else None, error,
                         parsed.cost_usd if parsed is not None else 0.0, round(seconds, 4),
                         dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        return {"blocks": nb, "tables": nt, "rows": nr}

    def commit(self) -> None:
        self.db.commit()

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    # --- reads used by the checks ---------------------------------------
    def texts(self, path: str) -> list[str]:
        """Everything searchable from one file: block texts, then each table
        row rendered "col: value; col: value"."""
        out = [r[0] for r in self.db.execute("SELECT text FROM blocks WHERE path=? ORDER BY seq", (path,))]
        for name, cols in self.db.execute("SELECT table_name, columns FROM tables_index WHERE path=?", (path,)):
            cols = json.loads(cols)
            for row in self.db.execute(f"SELECT * FROM {q(name)}"):
                out.append("; ".join(f"{c}: {v}" for c, v in zip(cols, row[2:]) if v not in (None, "")))
        return out
