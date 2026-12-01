"""SQL guard rail (ADR-0007, constitution II). One read-only statement on
allowed tables, whatever the model writes. The database role (agent_reader,
data-model.md) is the second lock; this is the first."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FORBIDDEN = {
    "insert", "update", "delete", "merge", "drop", "alter", "create", "truncate",
    "grant", "revoke", "copy", "call", "do", "execute", "prepare", "vacuum",
    "analyze", "listen", "notify", "lock", "set", "reset", "comment", "security",
    "refresh", "reindex", "cluster", "import", "load", "attach", "detach",
    "pragma", "install", "export",
}
FORBIDDEN_FUNCS = re.compile(
    r"\b(pg_read_file|pg_read_binary_file|pg_ls_dir|pg_sleep|lo_import|lo_export|"
    r"dblink\w*|read_csv\w*|read_parquet|read_json\w*|glob|http_get)\s*\(", re.I)


class SqlRejected(ValueError):
    pass


def _strip(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"'(?:[^']|'')*'", "''", sql)   # blank out string literals


@dataclass
class SqlGuard:
    allowed_tables: set[str] = field(default_factory=set)   # empty = no SQL at all
    max_rows: int = 200
    timeout_s: float = 5.0                                  # ADR-0007: 5 s

    def check(self, sql: str) -> str:
        body = _strip(sql).strip().rstrip(";").strip()
        if not body:
            raise SqlRejected("empty query")
        if ";" in body:
            raise SqlRejected("only one statement is allowed")
        words = re.findall(r"[a-z_][a-z0-9_]*", body.lower())
        if words[0] not in ("select", "with"):
            raise SqlRejected("only SELECT (or WITH ... SELECT) is allowed")
        bad = sorted(set(words) & FORBIDDEN)
        if bad:
            raise SqlRejected(f"not allowed in a read-only query: {', '.join(bad)}")
        if FORBIDDEN_FUNCS.search(body):
            raise SqlRejected("that function is not allowed")
        ctes = {m.lower() for m in re.findall(r"(?:with|,)\s*([a-z_][\w]*)\s+as\s*\(", body, re.I)}
        tables = {t.lower() for t in re.findall(
            r"\b(?:from|join)\s+([a-z_][\w]*(?:\.[a-z_][\w]*)?)", body, re.I)}
        unknown = sorted(t for t in tables - ctes if t not in self.allowed_tables)
        if unknown:
            raise SqlRejected(f"tables not allowed: {', '.join(unknown)}")
        return body
