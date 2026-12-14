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


_SQL_FUNCS_WITH_FROM = re.compile(r"\b(extract|substring|trim|overlay|position)\s*\(", re.I)


def _hide_function_from(body: str) -> str:
    """extract(year FROM d), substring(s FROM 2 FOR 3), trim(x FROM s): this
    FROM is not a table. Swap it for a comma inside those calls."""
    out, i = [], 0
    for m in _SQL_FUNCS_WITH_FROM.finditer(body):
        if m.start() < i:
            continue
        depth, j = 0, m.end() - 1
        while j < len(body):
            depth += {"(": 1, ")": -1}.get(body[j], 0)
            if depth == 0:
                break
            j += 1
        out.append(body[i:m.end()])
        out.append(re.sub(r"\b(from|for|placing)\b", ",", body[m.end():j], flags=re.I))
        i = j
    out.append(body[i:])
    return "".join(out)


def _unquote(m: re.Match) -> str:
    """"Log_Web_Access" -> log_web_access. A quoted name is read as the plain
    name, so a quoted table cannot slip past the allowlist and a quoted
    function (\"pg_sleep\"(1)) cannot slip past the function check. Odd
    characters become _, so a name like "a b" never matches an allowed table."""
    return re.sub(r"\W", "_", m.group(1).replace('""', '"')).lower() or "_"


def _strip(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)    # blank out string literals
    return re.sub(r'"((?:[^"]|"")*)"', _unquote, sql)   # read quoted names as plain names


_STOP = re.compile(r"\b(where|group|order|having|limit|offset|fetch|window|union|intersect|except|"
                   r"join|inner|left|right|full|cross|natural|on|using|returning|for)\b", re.I)
_NAME = re.compile(r"(?:lateral\s+|only\s+)?(?!(?:lateral|only)\b)([a-z_]\w*(?:\.[a-z_]\w*)?)\b(?!\s*\()", re.I)


def referenced_tables(body: str) -> set[str]:
    """Every table name after FROM (comma lists too) or JOIN. Subqueries in
    brackets and function calls (generate_series(...)) are not tables; the
    tables inside a subquery are found by its own FROM."""
    body = _hide_function_from(body)
    found = set()
    for m in re.finditer(r"\bjoin\s+", body, re.I):
        n = _NAME.match(body, m.end())
        if n:
            found.add(n.group(1).lower())
    for m in re.finditer(r"\bfrom\b", body, re.I):
        depth, j, start = 0, m.end(), m.end()
        items, k = [], start
        while j < len(body):
            ch = body[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and ch == ",":
                items.append(body[k:j])
                k = j + 1
            elif depth == 0 and _STOP.match(body, j) and (j == 0 or not (body[j - 1].isalnum() or body[j - 1] == "_")):
                break
            j += 1
        items.append(body[k:j])
        for it in items:
            n = _NAME.match(it.strip())
            if n:
                found.add(n.group(1).lower())
    return found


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
        tables = referenced_tables(body)
        unknown = sorted(t for t in tables - ctes if t not in self.allowed_tables)
        if unknown:
            raise SqlRejected(f"tables not allowed: {', '.join(unknown)}")
        return body
