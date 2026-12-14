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
                  columns jsonb [{"name": original, "pg": postgres name, "type": sql type}],
                  family, sig)

Typed columns (ADR-0022): a reader may give a SQL type per column (the log
reader does: status integer, ts timestamp, ...). Other columns stay text,
values as written. A value that does not fit its type is kept as NULL and
counted, never guessed.

Family views: tables of one family (every web access log) get one view,
log_<family>, that stacks them (UNION ALL), so one query covers all months.

Log messages: a family table's "message" column gets a full-text (GIN)
index, so a query can find words in log lines with
    WHERE to_tsvector('english', coalesce(message, '')) @@ plainto_tsquery('english', 'SMTP slow')

Re-loads: each table carries a signature (its file's SHA-256, columns, types
and row count). A table whose signature changed is loaded again; a table no
longer in the parse store is dropped. So a re-parse never leaves old rows.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time

TYPES = {"integer": "integer", "bigint": "bigint", "numeric": "numeric", "timestamp": "timestamp"}
_CHECK = {"integer": re.compile(r"^-?\d{1,9}$"), "bigint": re.compile(r"^-?\d{1,18}$"),
          "numeric": re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$"),
          "timestamp": re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d(\.\d+)?)?$")}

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


def _fit(v, ty: str):
    """The value as written if it fits the column type, else None."""
    if v is None:
        return None
    v = str(v).replace("\x00", "")
    if ty == "text":
        return v
    v = v.strip()
    return v if _CHECK[ty].match(v) else None


def table_sig(parse_db: sqlite3.Connection, tname: str, path: str, cols_json: str, types_json, nrows) -> str:
    digest = parse_db.execute("SELECT sha256 FROM files WHERE path=?", (path,)).fetchone()
    blob = json.dumps([digest[0] if digest else "", cols_json, types_json, nrows])
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def load(con, parse_db: sqlite3.Connection, schema: str, paths: set[str] | None = None,
         fresh: bool = False, log=print) -> dict:
    """Copy every table of the parse store (or of `paths`) into `schema`.
    Skips tables whose signature is unchanged."""
    t0 = time.perf_counter()
    if fresh:
        con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    con.execute(f"""CREATE TABLE IF NOT EXISTS {schema}.tables_index (
        pg_table text PRIMARY KEY, sqlite_table text NOT NULL UNIQUE, path text NOT NULL,
        source_table text NOT NULL, rows bigint NOT NULL, columns jsonb NOT NULL)""")
    con.execute(f"ALTER TABLE {schema}.tables_index ADD COLUMN IF NOT EXISTS family text")
    con.execute(f"ALTER TABLE {schema}.tables_index ADD COLUMN IF NOT EXISTS sig text")
    con.execute(f"ALTER TABLE {schema}.tables_index ADD COLUMN IF NOT EXISTS in_view text")
    con.commit()
    have_cols = {r[1] for r in parse_db.execute("PRAGMA table_info(tables_index)")}
    extra = ", types, family" if "types" in have_cols else ", NULL, NULL"
    src = [r for r in parse_db.execute(
        f"SELECT table_name, path, source_table, columns, rows{extra} FROM tables_index ORDER BY table_name")
        if paths is None or r[1] in paths]
    want = {r[0]: table_sig(parse_db, r[0], r[1], r[3], r[5], r[4]) for r in src}
    old = {r[0]: (r[1], r[2]) for r in con.execute(f"SELECT sqlite_table, pg_table, sig FROM {schema}.tables_index")}
    dropped = 0
    for sq, (pg_t, sig) in old.items():
        if sq not in want or want[sq] != sig:
            con.execute(f"DROP TABLE IF EXISTS {schema}.{q(pg_t)} CASCADE")
            con.execute(f"DELETE FROM {schema}.tables_index WHERE sqlite_table=%s", (sq,))
            dropped += 1
    con.commit()
    have = {r[0] for r in con.execute(f"SELECT sqlite_table FROM {schema}.tables_index")}
    seen = {r[0].lower() for r in con.execute(f"SELECT pg_table FROM {schema}.tables_index")}
    con.commit()
    todo = [r for r in src if r[0] not in have]
    rows_total = bad_values = 0
    for i, (tname, path, source_table, cols_json, nrows, types_json, family) in enumerate(todo, 1):
        cols = json.loads(cols_json)
        types = json.loads(types_json) if types_json else ["text"] * len(cols)
        types = [t if t in TYPES else "text" for t in types]
        pg_t = pg_name(tname, seen)
        cseen = {"source_file", "source_line"}
        mapping = [{"name": c, "pg": pg_name(c, cseen), "type": t} for c, t in zip(cols, types)]
        con.execute(f"DROP TABLE IF EXISTS {schema}.{q(pg_t)} CASCADE")
        con.execute(f"CREATE TABLE {schema}.{q(pg_t)} (source_file text NOT NULL, source_line text NOT NULL, "
                    + ", ".join(f"{q(m['pg'])} {TYPES.get(m['type'], 'text')}" for m in mapping) + ")")
        n = 0
        with con.cursor().copy(f"COPY {schema}.{q(pg_t)} FROM STDIN") as cp:
            for row in parse_db.execute(f"SELECT * FROM {q(tname)}"):
                vals = [None if row[0] is None else str(row[0]), None if row[1] is None else str(row[1])]
                for v, t in zip(row[2:], types):
                    fv = _fit(v, t)
                    if fv is None and v not in (None, "") and t != "text":
                        bad_values += 1
                    vals.append(fv)
                cp.write_row(vals)
                n += 1
        if family and any(m["pg"] == "message" for m in mapping):
            # free-text words of a log line stay findable without embedding
            # millions of lines: WHERE to_tsvector('english', message) @@ ...
            con.execute(f"CREATE INDEX ON {schema}.{q(pg_t)} USING gin (to_tsvector('english', coalesce(message, '')))")
        con.execute(f"INSERT INTO {schema}.tables_index (pg_table, sqlite_table, path, source_table, rows, "
                    "columns, family, sig) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (pg_t, tname, path, source_table, n, json.dumps(mapping, ensure_ascii=False),
                     family, want[tname]))
        con.commit()
        rows_total += n
        if i % 100 == 0 or i == len(todo):
            log(f"  tables {i}/{len(todo)} ({rows_total:,} rows, {time.perf_counter() - t0:.0f} s)")
    views = family_views(con, schema, log=log)
    views.update(partition_views(con, schema, log=log))
    from harness.analytics import grant_reader      # the agent's read-only role (ADR-0023)
    grant_reader(con, schema)
    totals = con.execute(f"SELECT count(*), coalesce(sum(rows), 0) FROM {schema}.tables_index").fetchone()
    size = con.execute("SELECT coalesce(sum(pg_total_relation_size(c.oid)), 0) FROM pg_class c "
                       "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind='r'",
                       (schema,)).fetchone()[0]
    con.commit()
    return {"schema": schema, "tables": totals[0], "rows": int(totals[1]), "loaded_now": len(todo),
            "rows_loaded_now": rows_total, "dropped_stale": dropped, "values_not_fitting_type": bad_values,
            "family_views": views, "seconds": round(time.perf_counter() - t0, 1), "bytes": int(size)}


def family_views(con, schema: str, log=print) -> dict:
    """One view per family: log_web_access = every web access log stacked.
    Only tables with the same columns are stacked; a family whose tables
    differ (a syslog with other KEY=VALUE pairs) uses the columns they share."""
    fams: dict[str, list[tuple[str, list[dict]]]] = {}
    for pg_t, fam, cols in con.execute(
            f"SELECT pg_table, family, columns FROM {schema}.tables_index WHERE family IS NOT NULL ORDER BY pg_table"):
        fams.setdefault(fam, []).append((pg_t, cols))
    out = {}
    for fam, tabs in fams.items():
        shared = [c["pg"] for c in tabs[0][1]]
        for _, cols in tabs[1:]:
            names = {c["pg"] for c in cols}
            shared = [c for c in shared if c in names]
        view = f"log_{fam}"
        sel = " UNION ALL ".join(
            f"SELECT source_file, source_line, {', '.join(q(c) for c in shared)} FROM {schema}.{q(t)}"
            for t, _ in tabs)
        con.execute(f"DROP VIEW IF EXISTS {schema}.{q(view)}")
        con.execute(f"CREATE VIEW {schema}.{q(view)} AS {sel}")
        con.execute(f"UPDATE {schema}.tables_index SET in_view=%s WHERE pg_table = ANY(%s)",
                    (view, [t for t, _ in tabs]))
        out[view] = {"tables": len(tabs), "columns": len(shared)}
    con.commit()
    if out:
        log(f"  family views: {', '.join(f'{v} ({d['tables']} tables)' for v, d in out.items())}")
    return out


def path_pattern(path: str) -> str:
    """The path with every run of digits as #: usage_daily/year=#/month=#/part-#.parquet."""
    return re.sub(r"\d+", "#", path)


def partition_views(con, schema: str, log=print) -> dict:
    """One view per set of split files (ADR-0023). Data split by month or year
    (datalake/usage_daily/year=2024/month=01/..., tickets_2021.json, ...)
    becomes one view when the tables have the same columns and types and
    their paths differ only in digits. One query then covers every month,
    and the table finder sees one card in place of 24. Tables whose columns
    drifted stay on their own. The view keeps source_file and source_line."""
    groups: dict[tuple, list[str]] = {}
    for pg_t, path, src, cols in con.execute(
            f"SELECT pg_table, path, source_table, columns FROM {schema}.tables_index "
            "WHERE family IS NULL ORDER BY path, pg_table"):
        cols = cols if isinstance(cols, list) else json.loads(cols)
        key = (path_pattern(path), path_pattern(src),
               json.dumps([[c["pg"], c.get("type", "text")] for c in cols]))
        groups.setdefault(key, []).append(pg_t)
    con.execute(f"UPDATE {schema}.tables_index SET in_view=NULL WHERE family IS NULL")
    for r in con.execute("SELECT table_name FROM information_schema.views WHERE table_schema=%s "
                         "AND table_name LIKE 'split\\_%%'", (schema,)).fetchall():
        con.execute(f"DROP VIEW IF EXISTS {schema}.{q(r[0])}")
    seen = {r[0].lower() for r in con.execute(f"SELECT pg_table FROM {schema}.tables_index")}
    seen |= {"log_" + r[0] for r in con.execute(
        f"SELECT DISTINCT family FROM {schema}.tables_index WHERE family IS NOT NULL")}
    out = {}
    for (pat, spat, cols_json), tabs in sorted(groups.items()):
        if len(tabs) < 2:
            continue
        stem = re.sub(r"^data/raw/", "", pat)
        stem = re.sub(r"[^a-z0-9]+", "_", re.sub(r"#", "", stem.lower())).strip("_")
        if spat not in ("rows", "records"):
            stem += "_" + re.sub(r"[^a-z0-9]+", "_", spat.lower().replace("#", "")).strip("_")
        view = pg_name("split_" + re.sub(r"_+", "_", stem), seen)
        names = ", ".join(q(c[0]) for c in json.loads(cols_json))
        sel = " UNION ALL ".join(f"SELECT source_file, source_line, {names} FROM {schema}.{q(t)}"
                                 for t in tabs)
        con.execute(f"CREATE VIEW {schema}.{q(view)} AS {sel}")
        con.execute(f"UPDATE {schema}.tables_index SET in_view=%s WHERE pg_table = ANY(%s)", (view, tabs))
        out[view] = {"tables": len(tabs), "columns": len(json.loads(cols_json))}
    con.commit()
    if out:
        log(f"  split-file views: {len(out)} views over {sum(d['tables'] for d in out.values())} tables")
    return out
