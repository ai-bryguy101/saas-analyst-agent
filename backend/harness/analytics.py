"""Agent SQL on the analytics tables (spec 004 US6, ADR-0023).

Step 2 loads every table the parser found (980 tables, 4.9M rows) into one
Postgres schema, tables_<8 hex>. This module lets the agent's SQL reach them
safely and find the right ones:

  1. Allowlist. The SQL guard rail allows every table and view in that
     schema, except tables_index (the loader's own list).
  2. Read-only role. The agent's SQL runs as analyst_reader: a role that
     cannot log in and can only SELECT in that schema, inside a READ ONLY
     transaction with a 5 s statement timeout. The guard is the first lock,
     the role is the second.
  3. Table cards. Code writes one short card per table: the source file,
     the columns with their types, the row count and one sample row. Tables
     of one log family (12 monthly web access logs) get one card for their
     view (log_web_access), because one query should cover all months.
  4. Table finder. 980 cards do not fit in a 4K prompt. The finder picks the
     k cards that fit a question: embedder similarity and keyword (BM25)
     match, merged by rank (RRF, the same merge as hybrid passage search).
  5. Profiler. With the setup switch sql.profiler on, the chosen tables get
     the automatic profiler's notes (ADR-0017) in place of the plain cards.
     Each table is profiled once and cached.

Nothing here reads the SQL exam's questions or answers.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

READER = "analyst_reader"
HIDDEN = {"tables_index"}
SOURCE_COLS = {"source_file", "source_line"}
CATALOG_VERSION = "c2"
RRF_K = 60


# ---- schema, role, reader -----------------------------------------------------

def schema_for_setup(setup, root: Path) -> str:
    from harness.ingest.build import parse_store_for
    from harness.ingest.tables import schema_for
    return schema_for(parse_store_for(setup, root))


def grant_reader(con, schema: str) -> None:
    """Create analyst_reader if missing and let it SELECT in `schema` only.
    Called by the loader after every load, so new tables are covered."""
    cur = con.cursor()
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,))
    if not cur.fetchone():
        cur.execute(f"CREATE ROLE {READER} NOLOGIN")
    cur.execute(f"GRANT USAGE ON SCHEMA {schema} TO {READER}")
    cur.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {READER}")
    for t in HIDDEN:
        cur.execute(f"REVOKE ALL ON {schema}.{t} FROM {READER}")
    cur.execute("SELECT current_user")
    me = cur.fetchone()[0]
    cur.execute(f"GRANT {READER} TO {me}")      # so the harness may SET ROLE to it
    con.commit()


@contextmanager
def reader(schema: str, timeout_s: float = 5.0):
    """A connection that can only read the analytics tables."""
    from harness.sqlexam.db import connect
    with connect() as con:
        with con.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}")
            cur.execute(f"SET LOCAL ROLE {READER}")
            cur.execute(f"SET LOCAL search_path = {schema}")
        try:
            yield con
        finally:
            con.rollback()


def run_select(schema: str, sql: str, timeout_s: float = 5.0, max_rows: int = 200):
    """Run one SELECT as analyst_reader. Returns (columns, rows, truncated)."""
    from harness.sqlexam.compare import normalize
    with reader(schema, timeout_s) as con:
        cur = con.execute(sql)
        cols = [d.name for d in (cur.description or [])]
        got = cur.fetchmany(max_rows + 1)
    rows = [[normalize(v) for v in r] for r in got[:max_rows]]
    return cols, rows, len(got) > max_rows


def allowed_names(con, schema: str) -> set[str]:
    rows = con.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'm')", (schema,)).fetchall()
    return {r[0].lower() for r in rows} - HIDDEN


def db_signature(con, schema: str) -> str:
    """Changes whenever a table is loaded again or dropped."""
    rows = con.execute(f"SELECT pg_table, coalesce(sig, '') FROM {schema}.tables_index ORDER BY 1").fetchall()
    return hashlib.sha1(json.dumps(rows).encode()).hexdigest()[:12]


# ---- table cards ----------------------------------------------------------------

FAMILY_WORDS = {"web_access": "web access log requests http status path user agent response time",
                "app_log": "application log level error warning logger request message",
                "syslog": "syslog firewall network traffic source destination port protocol"}


@dataclass
class TableCard:
    name: str                     # the name SQL uses
    kind: str                     # table | view
    files: list[str]
    source_table: str
    family: str | None
    rows: int
    columns: list[list[str]]      # [postgres name, type, name in the file]
    sample: list = field(default_factory=list)

    def text(self) -> str:
        if self.kind == "view":
            src = f"{len(self.files)} files stacked, {self.files[0]} .. {self.files[-1]}"
        else:
            src = self.files[0] + (f" ({self.source_table})" if self.source_table not in ("", "rows") else "")
        cols = ", ".join(f"{c[0]} {c[1]}" + (f" [{c[2]}]" if c[2] and c[2] != c[0] else "")
                         for c in self.columns)
        out = f"TABLE {self.name}: {self.rows:,} rows, from {src}\n  columns: {cols}"
        if self.sample:
            out += "\n  sample: " + " | ".join(_short(v) for v in self.sample)
        return out

    def search_text(self) -> str:
        words = [self.name, " ".join(self.files[:1] + self.files[-1:]), self.source_table]
        words += [f"{c[0]} {c[2]}" for c in self.columns]
        if self.family:
            words.append(FAMILY_WORDS.get(self.family, self.family))
        return " ".join(words)


def _short(v, n: int = 30) -> str:
    s = "NULL" if v is None else str(v).replace("\n", " ")
    return s if len(s) <= n else s[: n - 3] + "..."


def build_cards(con, schema: str) -> list[TableCard]:
    """One card per table, and one per view (log families and split files)
    in place of its member tables."""
    from harness.ingest.tables import q
    from harness.sqlexam.compare import normalize
    have_view = con.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=%s "
                            "AND table_name='tables_index' AND column_name='in_view'", (schema,)).fetchone()
    idx = con.execute(f"SELECT pg_table, path, source_table, rows, columns, family, "
                      f"{'in_view' if have_view else 'NULL'} FROM {schema}.tables_index ORDER BY pg_table").fetchall()
    cards: list[TableCard] = []
    views: dict[str, list] = {}
    for pg_t, path, src, rows, cols, fam, in_view in idx:
        if in_view:
            views.setdefault(in_view, []).append((path, src, int(rows), fam))
            continue
        cols = cols if isinstance(cols, list) else json.loads(cols)
        cards.append(TableCard(pg_t, "table", [path], src, None, int(rows),
                               [[c["pg"], c.get("type", "text"), c["name"]] for c in cols]))
    for view, members in sorted(views.items()):
        vcols = con.execute("SELECT column_name, data_type FROM information_schema.columns "
                            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                            (schema, view)).fetchall()
        if not vcols:
            continue
        cards.append(TableCard(view, "view", sorted(m[0] for m in members), members[0][1], members[0][3],
                               sum(m[2] for m in members),
                               [[c, "timestamp" if t.startswith("timestamp") else t, c]
                                for c, t in vcols if c not in SOURCE_COLS]))
    for c in cards:
        cols = ", ".join(q(x[0]) for x in c.columns)
        if cols:
            row = con.execute(f"SELECT {cols} FROM {schema}.{q(c.name)} LIMIT 1").fetchone()
            c.sample = [normalize(v) for v in row] if row else []
    return cards


def cards_path(index_root: Path, schema: str, sig: str) -> Path:
    return index_root / "sql-catalog" / f"{schema}-{sig}-{CATALOG_VERSION}.json"


def load_cards(index_root: Path, schema: str, log=print) -> tuple[list[TableCard], str]:
    """The cards for the loaded tables, built once per table load."""
    from harness.sqlexam.db import connect
    with connect() as con:
        sig = db_signature(con, schema)
        p = cards_path(index_root, schema, sig)
        if p.exists():
            return [TableCard(**c) for c in json.loads(p.read_text())], sig
        log(f"writing table cards for schema {schema} (once per table load)")
        cards = build_cards(con, schema)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([asdict(c) for c in cards], ensure_ascii=False))
    return cards, sig


# ---- table finder ---------------------------------------------------------------

_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = {"the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "by", "is", "are", "was",
              "how", "many", "what", "which", "with", "per", "each", "from", "data", "raw", "csv",
              "rows", "row", "table", "tables", "file", "files", "t", "gz", "log", "txt", "json"}


def tokens(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(text.lower().replace("_", " ")):
        if t in _STOPWORDS or len(t) < 2:
            continue
        out.append(t[:-1] if len(t) > 3 and t.endswith("s") else t)
    return out


class Finder:
    """Picks the k table cards that fit a question: BM25 on the card words
    and embedder cosine, merged by rank (RRF)."""

    def __init__(self, cards: list[TableCard], embedder=None, vectors=None):
        self.cards = cards
        self.docs = [tokens(c.search_text()) for c in cards]
        self.df: dict[str, int] = {}
        for d in self.docs:
            for t in set(d):
                self.df[t] = self.df.get(t, 0) + 1
        self.avg = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        self.embedder = embedder
        self.vectors = vectors
        if embedder is not None and vectors is None:
            self.vectors = embedder.embed([c.text() for c in cards], "document")

    def bm25(self, query: str) -> list[float]:
        qt = set(tokens(query))
        n = len(self.docs)
        out = []
        for d in self.docs:
            tf: dict[str, int] = {}
            for t in d:
                if t in qt:
                    tf[t] = tf.get(t, 0) + 1
            s = 0.0
            for t, f in tf.items():
                idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(d) / self.avg))
            out.append(s)
        return out

    def find(self, query: str, k: int = 6) -> list[TableCard]:
        scores = self.bm25(query)
        kw = sorted((i for i in range(len(self.cards)) if scores[i] > 0), key=lambda i: -scores[i])
        fused: dict[int, float] = {}
        for r, i in enumerate(kw[:100]):
            fused[i] = fused.get(i, 0) + 1 / (RRF_K + r + 1)
        if self.embedder is not None and self.vectors:
            qv = self.embedder.embed([query], "query")[0]
            sims = [_cos(qv, v) for v in self.vectors]
            for r, i in enumerate(sorted(range(len(sims)), key=lambda i: -sims[i])[:100]):
                fused[i] = fused.get(i, 0) + 1 / (RRF_K + r + 1)
        best = sorted(fused, key=lambda i: (-fused[i], self.cards[i].name))[:k]
        return [self.cards[i] for i in best]


def _cos(a, b) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


# ---- the per-setup bundle the frame and the SQL exam use -----------------------

@dataclass
class Analytics:
    schema: str
    sig: str
    cards: list[TableCard]
    finder: Finder
    allowed: set[str]
    find_k: int = 6
    profiler: bool = False
    index_root: Path | None = None

    @classmethod
    def open(cls, setup, root: Path, embedder, index_root: Path, log=print) -> "Analytics":
        from harness.sqlexam.db import connect
        schema = schema_for_setup(setup, root)
        cards, sig = load_cards(index_root, schema, log)
        with connect() as con:
            allowed = allowed_names(con, schema)
        vectors = _card_vectors(index_root, schema, sig, cards, embedder, setup)
        return cls(schema, sig, cards, Finder(cards, embedder, vectors), allowed,
                   setup.sql.find_tables, setup.sql.profiler, index_root)

    def describe(self, query: str, tool: bool = True) -> str:
        """What describe_schema shows: the k tables that fit `query`, as
        cards or, with the profiler on, as profiler notes. tool=False drops
        the line about asking again (the one-shot SQL exam has no tools)."""
        found = self.finder.find(query, self.find_k)
        head = (f"{len(found)} of {len(self.cards)} tables, picked for: {query.strip()[:120]}\n"
                + ("Ask describe_schema again with another topic to see other tables. " if tool else "")
                + "Every table also has source_file and source_line columns: the file and line "
                "each row came from.")
        if self.profiler:
            notes = profile_notes(self.schema, self.sig, [c.name for c in found], self.index_root)
            return head + "\n\n" + "\n\n".join(n.text() for n in notes)
        return head + "\n\n" + "\n\n".join(c.text() for c in found)

    def run_select(self, sql: str, timeout_s: float = 5.0, max_rows: int = 200):
        return run_select(self.schema, sql, timeout_s, max_rows)


def _card_vectors(index_root: Path, schema: str, sig: str, cards, embedder, setup):
    """Card vectors, cached per embedder setting (the voyage run costs tokens)."""
    if embedder is None:
        return None
    e = setup.parts["embedder"]
    key = hashlib.sha1(json.dumps([e.part, e.settings], sort_keys=True).encode()).hexdigest()[:8]
    p = index_root / "sql-catalog" / f"{schema}-{sig}-{CATALOG_VERSION}-vec-{key}.json"
    if p.exists():
        return json.loads(p.read_text())
    vecs = [list(map(float, v)) for v in embedder.embed([c.text() for c in cards], "document")]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(vecs))
    return vecs


# ---- profiler notes for chosen tables ------------------------------------------

def profile_notes(schema: str, sig: str, names: list[str], index_root: Path, log=lambda *_: None):
    """Profiler notes for `names`, each table profiled once and cached, with
    the join test run among the chosen tables only."""
    from harness import sql_profiler as sp
    from harness.sqlexam.db import connect
    d = index_root / "sql-profile" / f"{schema}-{sig}-{sp.PROFILER_VERSION}"
    notes, values = [], {}
    con = None
    try:
        for name in names:
            p = d / f"{name}.json"
            if p.exists():
                raw = json.loads(p.read_text())
            else:
                if con is None:
                    con = connect()
                cur = con.cursor()
                cols = sp._columns(cur, schema, {name}).get(name, [])
                note, vals = sp.profile_table(cur, schema, name, cols, SOURCE_COLS)
                con.commit()
                raw = {"note": asdict(note), "values": {c: sorted(v) for c, v in vals.items()}}
                d.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(raw, ensure_ascii=False))
                log(f"  profiled {name}: {note.rows:,} rows")
            t = raw["note"]
            notes.append(sp.TableNote(t["table"], t["rows"], t["sampled"],
                                      [sp.Column(**{**c, "values": [tuple(v) for v in c["values"]],
                                                    "shape": tuple(c["shape"]) if c["shape"] else None,
                                                    "joins": []}) for c in t["columns"]]))
            values.update({(name, c): set(v) for c, v in raw["values"].items()})
    finally:
        if con is not None:
            con.close()
    sp._find_joins(notes, values)
    return notes
