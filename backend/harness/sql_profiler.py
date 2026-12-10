"""Automatic table profiler (ADR-0017). A switch in the setup turns it on:

    sql: {profiler: true}

It is general on purpose: code reads whatever tables a Postgres schema holds
and writes a short note per table. Nobody hand-writes a note, and nothing in
it comes from the SQL exam's questions or answers. That is the fairness test
Bryan set on Dec 10: help the model "in general for any situation and any
information", not for our exact scenario.

What the profiler does, per table:
  1. reads the columns and types from Postgres's own catalog
  2. measures each column in one pass: filled share, distinct count, min/max
     (big tables are read through a repeatable TABLESAMPLE)
  3. for a column with 20 or fewer distinct values, keeps the top 5 values
  4. for a text column, finds its most common shape (002318 -> 999999,
     14/03/2019 -> 99/99/9999), which shows codes and dates stored as text
  5. tags ID-like columns, then tests every pair of ID-like columns in
     different tables: what share of 1,000 values from one appear in the other
     (also after removing leading zeros). A high share marks a likely join.

The notes are cached per database version, so they are built once."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

PROFILER_VERSION = "p1"
LOW_DISTINCT = 20            # at or below: show the values
BIG_TABLE = 200_000          # above: read a sample
JOIN_SAMPLE = 1_000          # values tested per join candidate
JOIN_MIN_SHARE = 0.5
ID_NAME = re.compile(r"(^id$|_id$|_no$|_num$|_number$|_key$|_code$|^cust_no$)", re.I)
ID_TYPES = {"text", "character varying", "integer", "bigint", "uuid", "character"}


@dataclass
class Column:
    name: str
    type: str
    filled: float = 1.0
    distinct: int = 0
    low: str | None = None
    high: str | None = None
    values: list[tuple[str, float]] = field(default_factory=list)   # (value, share)
    shape: tuple[str, float] | None = None
    id_like: bool = False
    joins: list[tuple[str, float, str]] = field(default_factory=list)  # (table.col, share, how)


@dataclass
class TableNote:
    table: str
    rows: int
    sampled: bool
    columns: list[Column]

    def text(self) -> str:
        head = f"TABLE {self.table}: {self.rows:,} rows" + (" (profiled from a sample)" if self.sampled else "")
        lines = [head]
        for c in self.columns:
            bits = []
            if c.id_like:
                unique = self.rows and c.distinct >= 0.99 * self.rows * c.filled
                bits.append("ID, " + ("all different" if unique else f"{c.distinct:,} different values"))
            if c.filled < 0.995:
                bits.append(f"empty {100 * (1 - c.filled):.0f}%")
            if c.values:
                bits.append("values " + ", ".join(f"{v} {100 * s:.0f}%" for v, s in c.values))
            elif c.low is not None and not c.id_like:
                bits.append(f"{c.low} .. {c.high}")
            if c.shape and not c.values:
                bits.append(f"shape {c.shape[0]} ({100 * c.shape[1]:.0f}%)")
            for target, share, how in c.joins:
                bits.append(f"joins {target} ({100 * share:.0f}% match{', ' + how if how else ''})")
            lines.append(f"  {c.name} {c.type}" + (": " + "; ".join(bits) if bits else ""))
        return "\n".join(lines)


def shape_of(v: str) -> str:
    s = re.sub(r"[0-9]", "9", v)
    s = re.sub(r"[A-Z]", "A", s)
    s = re.sub(r"[a-z]", "a", s)
    s = re.sub(r"a{2,}", "a+", s)
    s = re.sub(r"A{2,}", "A+", s)
    return s[:24]


def _short(v, n=24) -> str:
    s = str(v)
    if s == "":
        return "''"
    if re.match(r"\d{4}-\d\d-\d\d[ T]", s):
        s = s[:10]
    return s if len(s) <= n else s[: n - 3] + "..."


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def profile_schema(con, schema: str, log=lambda *_: None) -> list[TableNote]:
    cur = con.cursor()
    cur.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                   WHERE table_schema = %s AND table_name NOT LIKE '\\_%%'
                   ORDER BY table_name, ordinal_position""", (schema,))
    by_table: dict[str, list[tuple[str, str]]] = {}
    for t, c, ty in cur.fetchall():
        by_table.setdefault(t, []).append((c, "text[]" if ty == "ARRAY" else ty))
    notes: list[TableNote] = []
    values_for_joins: dict[tuple[str, str], set[str]] = {}
    for table, cols in by_table.items():
        fq = f"{_q(schema)}.{_q(table)}"
        cur.execute(f"SELECT count(*) FROM {fq}")
        rows = cur.fetchone()[0]
        sampled = rows > BIG_TABLE
        src = f"{fq} TABLESAMPLE SYSTEM ({max(1, math.ceil(100 * BIG_TABLE / rows))}) REPEATABLE (7)" if sampled else fq
        parts = ["count(*)"]
        for c, ty in cols:
            parts.append(f"count({_q(c)})")
            parts.append(f"count(DISTINCT {_q(c)})")
            if ty not in ("text", "text[]", "boolean", "character varying", "jsonb", "json"):
                parts += [f"min({_q(c)})::text", f"max({_q(c)})::text"]
        cur.execute(f"SELECT {', '.join(parts)} FROM {src}")
        r = list(cur.fetchone())
        n = r.pop(0) or 1
        columns = []
        for c, ty in cols:
            col = Column(c, ty, filled=r.pop(0) / n, distinct=r.pop(0))
            if ty not in ("text", "text[]", "boolean", "character varying", "jsonb", "json"):
                col.low, col.high = _short(r.pop(0)), _short(r.pop(0))
            if 0 < col.distinct <= LOW_DISTINCT and ty != "text[]":
                cur.execute(f"SELECT {_q(c)}::text, count(*) FROM {src} WHERE {_q(c)} IS NOT NULL "
                            f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5")
                nn = max(1, round(col.filled * n))
                col.values = [(_short(v), k / nn) for v, k in cur.fetchall()]
            spaced = 0.0
            if ty in ("text", "character varying") and col.distinct and not col.values:
                cur.execute(f"SELECT {_q(c)} FROM {src} WHERE {_q(c)} IS NOT NULL ORDER BY md5({_q(c)}) LIMIT 400")
                shapes: dict[str, int] = {}
                got = [v for (v,) in cur.fetchall()]
                spaced = sum(" " in v.strip() for v in got) / len(got)
                for v in got:
                    shapes[shape_of(v)] = shapes.get(shape_of(v), 0) + 1
                top, k = max(shapes.items(), key=lambda kv: kv[1])
                if k / len(got) >= 0.6 and len(top) <= 16 and "a+" not in top:
                    col.shape = (top, k / len(got))
            # an ID: a key-like name, or nearly every value different and no
            # spaces in the values (so names and free text are not IDs)
            col.id_like = (ty in ID_TYPES and col.distinct > LOW_DISTINCT
                           and (bool(ID_NAME.search(c))
                                or (col.distinct >= 0.95 * col.filled * n and spaced < 0.1)))
            if col.id_like:
                cur.execute(f"SELECT DISTINCT {_q(c)}::text FROM {fq} WHERE {_q(c)} IS NOT NULL")
                values_for_joins[(table, c)] = {v for (v,) in cur.fetchall()}
            columns.append(col)
        notes.append(TableNote(table, rows, sampled, columns))
        log(f"  profiled {table}: {rows:,} rows, {len(cols)} columns")
    _find_joins(notes, values_for_joins)
    return notes


def _find_joins(notes: list[TableNote], values: dict[tuple[str, str], set[str]]) -> None:
    stripped = {k: {v.lstrip("0") for v in s} for k, s in values.items()}
    cols = {(n.table, c.name): c for n in notes for c in n.columns}
    keys = sorted(values)
    for a in keys:
        rng = random.Random(f"{a[0]}.{a[1]}")
        pool = sorted(values[a])
        sample = rng.sample(pool, min(JOIN_SAMPLE, len(pool)))
        if len(sample) < LOW_DISTINCT:
            continue
        found = []
        for b in keys:
            if b[0] == a[0]:
                continue
            share = sum(v in values[b] for v in sample) / len(sample)
            how = ""
            if share < JOIN_MIN_SHARE:
                s2 = sum(v.lstrip("0") in stripped[b] for v in sample) / len(sample)
                if s2 >= JOIN_MIN_SHARE and s2 > share + 0.2:
                    share, how = s2, "after removing leading zeros"
            if share >= JOIN_MIN_SHARE:
                found.append((f"{b[0]}.{b[1]}", share, how))
        cols[a].joins = sorted(found, key=lambda x: -x[1])[:3]


# ---- cache and selection -------------------------------------------------------

def _cache_path(index_root: Path, schema: str, db_version: str) -> Path:
    return index_root / "sql-profile" / f"{schema}-{db_version}-{PROFILER_VERSION}.json"


def load_or_build(schema: str, db_version: str, index_root: Path, log=print) -> list[TableNote]:
    """Profile once per database version; later calls read the cache."""
    from harness.sqlexam.db import connect
    p = _cache_path(index_root, schema, db_version)
    if p.exists():
        raw = json.loads(p.read_text())
        return [TableNote(t["table"], t["rows"], t["sampled"],
                          [Column(**{**c, "values": [tuple(v) for v in c["values"]],
                                     "shape": tuple(c["shape"]) if c["shape"] else None,
                                     "joins": [tuple(j) for j in c["joins"]]})
                           for c in t["columns"]]) for t in raw]
    log(f"profiling schema {schema} (once per database version)")
    with connect() as con:
        notes = profile_schema(con, schema, log)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([asdict(n) for n in notes], indent=1))
    return notes


def _cos(a, b) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def notes_for(question: str, notes: list[TableNote], embedder, k: int) -> str:
    """The notes that go in the prompt. k = 0 means every table. Otherwise the
    setup's embedder picks the k tables closest to the question."""
    if k and k < len(notes):
        texts = [n.text() for n in notes]
        vecs = embedder.embed(texts, "document")
        qv = embedder.embed([question], "query")[0]
        ranked = sorted(range(len(notes)), key=lambda i: -_cos(qv, vecs[i]))[:k]
        notes = [notes[i] for i in sorted(ranked)]
    return "\n\n".join(n.text() for n in notes)


def version_of(notes: list[TableNote]) -> str:
    return hashlib.sha256(json.dumps([asdict(n) for n in notes]).encode()).hexdigest()[:12]
