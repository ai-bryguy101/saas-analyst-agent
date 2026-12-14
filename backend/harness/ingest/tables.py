"""Copy the parse store's tables into Postgres (spec 004).

Rows from tabular files (CSV, sheets, Parquet, XML lists ...) become SQL rows,
not text passages: an analyst question like "churn rate of accounts with
sync failures" needs a JOIN and an AVG, which text search cannot do.

Every row keeps source_file and source_line, so an answer from SQL can still
cite the exact line of the raw file.

The tables depend only on the parser setup, not on chunk settings, so they
go in one schema per parse store: tables_<8 hex of the parse store path>.
Many chunk tests share it.

Postgres names hold at most 63 bytes. Longer table or column names are cut
and get a short hash so two never collide. tables_index keeps both names:

    tables_index (pg_table, sqlite_table, path, source_table, rows,
                  columns jsonb [{"name": original, "pg": postgres name}])
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

PG_MAX = 63


def pg_name(name: str, seen: set[str]) -> str:
    """A Postgres-safe name: cut to 63 bytes with a hash if needed, unique
    within `seen` (compared without case, as Postgres compares quoted names
    exactly but people do not)."""
    out = name
    if len(out.encode()) > PG_MAX:
        h = hashlib.sha1(name.encode()).hexdigest()[:6]
        cut = name.encode()[: PG_MAX - 7].decode("utf-8", "ignore")
        out = f"{cut}_{h}"
    base, n = out, 2
    while out.lower() in seen:
        suffix = f"_{n}"
        out = base.encode()[: PG_MAX - len(suffix)].decode("utf-8", "ignore") + suffix
        n += 1
    seen.add(out.lower())
    return out


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema_for(parse_store_path) -> str:
    return "tables_" + hashlib.sha1(str(parse_store_path.parent.name).encode()).hexdigest()[:8]


def load(con, parse_db: sqlite3.Connection, schema: str, paths: set[str] | None = None,
         fresh: bool = False, log=print) -> dict:
    """Copy every table of the parse store (or of `paths`) into `schema`.
    Skips the work if the schema already says it is complete."""
    t0 = time.perf_counter()
    if fresh:
        con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    con.execute(f"""CREATE TABLE IF NOT EXISTS {schema}.tables_index (
        pg_table text PRIMARY KEY, sqlite_table text NOT NULL UNIQUE, path text NOT NULL,
        source_table text NOT NULL, rows bigint NOT NULL, columns jsonb NOT NULL)""")
    con.commit()
    have = {r[0] for r in con.execute(f"SELECT sqlite_table FROM {schema}.tables_index")}
    seen = {r[0].lower() for r in con.execute(f"SELECT pg_table FROM {schema}.tables_index")}
    con.commit()
    todo = [r for r in parse_db.execute(
        "SELECT table_name, path, source_table, columns, rows FROM tables_index ORDER BY table_name")
        if (paths is None or r[1] in paths) and r[0] not in have]
    rows_total = 0
    for i, (tname, path, source_table, cols_json, nrows) in enumerate(todo, 1):
        cols = json.loads(cols_json)
        pg_t = pg_name(tname, seen)
        cseen = {"source_file", "source_line"}
        mapping = [{"name": c, "pg": pg_name(c, cseen)} for c in cols]
        con.execute(f"DROP TABLE IF EXISTS {schema}.{q(pg_t)}")
        con.execute(f"CREATE TABLE {schema}.{q(pg_t)} (source_file text NOT NULL, source_line text NOT NULL, "
                    + ", ".join(f"{q(m['pg'])} text" for m in mapping) + ")")
        n = 0
        with con.cursor().copy(f"COPY {schema}.{q(pg_t)} FROM STDIN") as cp:
            for row in parse_db.execute(f"SELECT * FROM {q(tname)}"):
                cp.write_row([None if v is None else str(v).replace("\x00", "") for v in row])
                n += 1
        con.execute(f"INSERT INTO {schema}.tables_index VALUES (%s,%s,%s,%s,%s,%s)",
                    (pg_t, tname, path, source_table, n, json.dumps(mapping, ensure_ascii=False)))
        con.commit()
        rows_total += n
        if i % 100 == 0 or i == len(todo):
            log(f"  tables {i}/{len(todo)} ({rows_total:,} rows, {time.perf_counter() - t0:.0f} s)")
    totals = con.execute(f"SELECT count(*), coalesce(sum(rows), 0) FROM {schema}.tables_index").fetchone()
    size = con.execute("SELECT coalesce(sum(pg_total_relation_size(c.oid)), 0) FROM pg_class c "
                       "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind='r'",
                       (schema,)).fetchone()[0]
    con.commit()
    return {"schema": schema, "tables": totals[0], "rows": int(totals[1]), "loaded_now": len(todo),
            "rows_loaded_now": rows_total, "seconds": round(time.perf_counter() - t0, 1), "bytes": int(size)}
