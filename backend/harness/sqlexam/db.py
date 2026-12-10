"""Postgres connection for the SQL exam (ADR-0004: Postgres is the store).

HARNESS_PG_DSN picks the database, e.g. "postgresql://postgres@localhost/saas_analyst".
The exam tables live in their own schema, sqlexam, so they never mix with the
real analytics tables that step 1 (parsing) will build later.

Two locks on the model's SQL (constitution II, ADR-0007):
  1. the SQL guard rail (one SELECT, only exam tables, no risky functions)
  2. the database itself: a READ ONLY transaction, a 5 second statement
     timeout, and the role sqlexam_reader that can only SELECT in sqlexam."""
from __future__ import annotations

import os
from contextlib import contextmanager

SCHEMA = "sqlexam"
READER = "sqlexam_reader"


class NoDatabase(RuntimeError):
    pass


def dsn() -> str:
    d = os.environ.get("HARNESS_PG_DSN")
    if not d:
        raise NoDatabase("Set HARNESS_PG_DSN to a Postgres database, for example "
                         "HARNESS_PG_DSN=postgresql://localhost/saas_analyst")
    return d


def _psycopg():
    try:
        import psycopg
    except ImportError as e:            # pragma: no cover
        raise NoDatabase("The SQL exam needs psycopg: pip install 'psycopg[binary]'") from e
    return psycopg


def connect(autocommit: bool = False):
    return _psycopg().connect(dsn(), autocommit=autocommit)


@contextmanager
def reader(timeout_s: float = 5.0):
    """A connection that can only read the exam tables, for the model's SQL."""
    with connect() as con:
        with con.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}")
            cur.execute(f"SET LOCAL ROLE {READER}")
            cur.execute(f"SET LOCAL search_path = {SCHEMA}")
        try:
            yield con
        finally:
            con.rollback()
