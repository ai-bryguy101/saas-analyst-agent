"""Load the SQL exam's tables from data/raw into Postgres (schema sqlexam).

These are "lightly loaded" v0 tables, made only so the SQL exam has
something real to query before step 1 (parsing) exists:

  * headers become snake_case and one table may gather many files (usage)
  * types are set where the source is clear (numbers, booleans, unix times)
  * a Zendesk custom field id becomes a named column (escalated_to_engineering)
  * every quirk that a careful analyst must handle is KEPT on purpose:
      - billing amounts are cents, except ledger_import_2017 rows (dollars)
      - crm_accounts.brix_cust_no lost its leading zeros ~45% of the time
      - soft deletes (is_deleted, deleted) and duplicate accounts stay in
      - country is spelled 11 ways; churned type is spelled 2 ways
      - support_tickets holds the 2024 export AND its overlapping retry
      - usage storage is MB until 2023-06 and GB from 2023-07 (two columns)
      - Kestrel dates stay as DD/MM/YYYY text; mainframe dates stay CYYMMDD

The exam is a fixed test: its tables and correct answers are frozen, so a
score today can be compared with a score next year. The real analytics
tables from step 1 are separate and may look different."""
from __future__ import annotations

import csv
import datetime as dt
import glob
import gzip
import hashlib
import io
import json
from pathlib import Path

from harness.sqlexam.db import READER, SCHEMA, connect

UTC = dt.timezone.utc


def _ts(v: str):
    return dt.datetime.fromtimestamp(int(v), UTC) if v not in ("", None) else None


def _num(v):
    return None if v in ("", None) else v


def _bool(v: str):
    return {"true": True, "false": False}.get(str(v).strip().lower())


# Each table: (DDL columns, row generator). Columns are in insert order.
def _billing_customers(raw: Path):
    with open(raw / "billing_v3_2017-now/customers.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            yield (r["id"], _ts(r["created"]), r["name"], r["description"], r["currency"],
                   r["metadata.sfdc_id"] or None, r["metadata.netsuite_id"] or None,
                   _bool(r["deleted"]), r["address_country"] or None)


def _billing_subscriptions(raw: Path):
    with open(raw / "billing_v3_2017-now/subscriptions.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            yield (r["id"], r["customer"], r["status"], r["plan"], int(r["quantity"]),
                   int(r["unit_amount"]), r["currency"], r["interval"],
                   _ts(r["current_period_start"]), _ts(r["current_period_end"]),
                   _ts(r["cancel_at"]), _ts(r["canceled_at"]), _ts(r["created"]),
                   _num(r["discount_percent"]), r["metadata.notes"] or None)


def _billing_invoices(raw: Path):
    with open(raw / "billing_v3_2017-now/invoices.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            yield (r["id"], r["number"], r["customer"], _ts(r["created"]), _ts(r["period_start"]),
                   _ts(r["period_end"]), r["status"], r["currency"], _num(r["subtotal"]),
                   _num(r["tax"]), _num(r["amount_due"]), _num(r["amount_paid"]), _ts(r["paid_at"]),
                   r["collection_method"], r["metadata.legacy_ledger_id"] or None,
                   r["metadata.source"] or None)


def _crm_accounts(raw: Path):
    with open(raw / "crm_salesforce_export_2026-10/Account.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            yield (r["Id"], _bool(r["IsDeleted"]), r["Name"], r["Type"] or None, r["Industry"] or None,
                   r["BillingCity"] or None, r["BillingState"] or None, r["BillingCountry"] or None,
                   dt.datetime.fromisoformat(r["CreatedDate"].replace("+0000", "+00:00")),
                   dt.datetime.fromisoformat(r["LastModifiedDate"].replace("+0000", "+00:00")),
                   r["BRIX_Cust_No__c"] or None, r["Billing_Customer_Id__c"] or None,
                   r["NetSuite_Internal_Id__c"] or None, r["Customer_Since__c"] or None,
                   r["Churn_Date__c"] or None, r["Churn_Reason__c"] or None, _num(r["ARR__c"]),
                   r["CurrencyIsoCode"] or None, r["Products__c"] or None)


def _brix_customers(raw: Path):
    # Copybook BRXCUST.CPY: fixed width, 150 bytes. Only the plain text fields
    # are loaded; open_date stays as the raw CYYMMDD text (C=0 19xx, C=1 20xx).
    with open(raw / "brix_mainframe/BRXCUST.TXT", encoding="ascii", newline="") as f:
        for line in f.read().splitlines():
            if len(line.strip()) < 20:
                continue
            yield (line[0:6], line[6:46].rstrip(), line[76:96].rstrip(), line[96:98],
                   line[115:116], line[116:123])


def _tenants(raw: Path):
    with open(raw / "product_events/tenants.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            yield (r["tenant_id"], r["display_name"], r["billing_customer"] or None,
                   r["region"] or None, r["created"] or None)


def _support_orgs(raw: Path):
    data = json.loads((raw / "support_zendesk_2020-2026/organizations.json").read_text("utf-8"))
    for o in data["organizations"]:
        of = o.get("organization_fields") or {}
        yield (o["id"], o["name"], of.get("ops_tenant") or None, of.get("billing_customer") or None,
               o.get("tags") or [])


def _support_tickets(raw: Path):
    folder = raw / "support_zendesk_2020-2026"
    files = sorted(folder.glob("tickets_*.jsonl*"))
    for p in files:
        opener = gzip.open if p.suffix == ".gz" else open
        with opener(p, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    t = json.loads(line)
                except json.JSONDecodeError:
                    continue            # the 2024 export was cut off mid-record
                cf = {c.get("id"): c.get("value") for c in t.get("custom_fields") or []}
                yield (t["id"], p.name, t.get("organization_id"),
                       dt.datetime.fromisoformat(t["created_at"].replace("Z", "+00:00")),
                       dt.datetime.fromisoformat(t["updated_at"].replace("Z", "+00:00"))
                       if t.get("updated_at") else None,
                       t.get("subject"), t.get("priority"), t.get("status"), t.get("tags") or [],
                       (t.get("via") or {}).get("channel"), cf.get(ESCALATED_FIELD))


ESCALATED_FIELD = 360004417231      # Zendesk custom field: escalated to engineering

_USAGE_NAMES = {
    "tenant_id": "tenant_id", "tenant": "tenant_id",
    "month": "month", "period": "month",
    "seats": "seats", "licensed_users": "seats", "seat_count": "seats",
    "active_users": "active_users", "mau": "active_users",
    "work_orders": "work_orders", "work_orders_created": "work_orders",
    "storage_mb": "storage_mb", "storage_gb": "storage_gb", "api_calls": "api_calls",
}


def _usage_monthly(raw: Path):
    for p in sorted((raw / "product_usage_exports").glob("usage_*.csv")):
        text = p.read_text("utf-8-sig")
        delim = ";" if text.split("\n", 1)[0].count(";") > text.split("\n", 1)[0].count(",") else ","
        for r in csv.DictReader(io.StringIO(text), delimiter=delim):
            v = {_USAGE_NAMES[k]: val for k, val in r.items() if k in _USAGE_NAMES}
            month = v["month"][:7] + "-01"
            yield (v["tenant_id"], dt.date.fromisoformat(month), _num(v.get("seats")),
                   _num(v.get("active_users")), _num(v.get("work_orders")),
                   _num(v.get("storage_mb")), _num(v.get("storage_gb")), _num(v.get("api_calls")))


def _kestrel_invoices(raw: Path):
    for p in sorted(glob.glob(str(raw / "billing_kestrel_2018-2022/*.csv"))):
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                yield (r["*ContactName"], r["InvoiceNumber"], r["Reference"] or None,
                       r["InvoiceDate"], r["DueDate"], _num(r["Total"]), _num(r["TaxTotal"]),
                       _num(r["InvoiceAmountPaid"]), _num(r["InvoiceAmountDue"]), r["Currency"],
                       r["Status"])


TABLES: dict[str, tuple[str, object, str]] = {
    "billing_customers": ("""
        id text PRIMARY KEY, created_at timestamptz, name text, description text, currency text,
        sfdc_id text, netsuite_id text, deleted boolean, country text""", _billing_customers,
        "data/raw/billing_v3_2017-now/customers.csv"),
    "billing_subscriptions": ("""
        id text PRIMARY KEY, customer_id text, status text, plan text, quantity integer,
        unit_amount integer, currency text, billing_interval text, current_period_start timestamptz,
        current_period_end timestamptz, cancel_at timestamptz, canceled_at timestamptz,
        created_at timestamptz, discount_percent numeric, notes text""", _billing_subscriptions,
        "data/raw/billing_v3_2017-now/subscriptions.csv"),
    "billing_invoices": ("""
        id text PRIMARY KEY, number text, customer_id text, created_at timestamptz,
        period_start timestamptz, period_end timestamptz, status text, currency text,
        subtotal numeric, tax numeric, amount_due numeric, amount_paid numeric, paid_at timestamptz,
        collection_method text, legacy_ledger_id text, source text""", _billing_invoices,
        "data/raw/billing_v3_2017-now/invoices.csv"),
    "crm_accounts": ("""
        id text PRIMARY KEY, is_deleted boolean, name text, type text, industry text,
        billing_city text, billing_state text, billing_country text, created_date timestamptz, last_modified_date timestamptz,
        brix_cust_no text, billing_customer_id text, netsuite_id text, customer_since date,
        churn_date date, churn_reason text, arr numeric, currency text, products text""",
        _crm_accounts, "data/raw/crm_salesforce_export_2026-10/Account.csv"),
    "brix_customers": ("""
        cust_no text, name text, city text, state text, status text, open_date_cyymmdd text""",
        _brix_customers, "data/raw/brix_mainframe/BRXCUST.TXT"),
    "tenants": ("""
        tenant_id text PRIMARY KEY, display_name text, billing_customer_id text, region text,
        created date""", _tenants, "data/raw/product_events/tenants.csv"),
    "support_orgs": ("""
        id bigint PRIMARY KEY, name text, ops_tenant text, billing_customer_id text, tags text[]""",
        _support_orgs, "data/raw/support_zendesk_2020-2026/organizations.json"),
    "support_tickets": ("""
        id bigint, export_file text, organization_id bigint, created_at timestamptz,
        updated_at timestamptz, subject text, priority text, status text, tags text[],
        channel text, escalated_to_engineering boolean""", _support_tickets, "data/raw/support_zendesk_2020-2026/tickets_*.jsonl*"),
    "usage_monthly": ("""
        tenant_id text, month date, seats integer, active_users integer, work_orders integer,
        storage_mb numeric, storage_gb numeric, api_calls bigint""", _usage_monthly,
        "data/raw/product_usage_exports/usage_*.csv"),
    "kestrel_invoices": ("""
        contact_name text, invoice_number text, reference text, invoice_date text, due_date text,
        total numeric, tax_total numeric, amount_paid numeric, amount_due numeric, currency text,
        status text""", _kestrel_invoices, "data/raw/billing_kestrel_2018-2022/*.csv"),
}


def _columns(ddl: str) -> list[str]:
    return [c.split()[0] for c in " ".join(ddl.split()).split(", ")]


def load(root: Path, log=print) -> dict[str, int]:
    """Drop and rebuild schema sqlexam. Takes about a minute. Returns row counts."""
    raw = root / "data" / "raw"
    counts = {}
    with connect() as con, con.cursor() as cur:
        cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        cur.execute(f"CREATE SCHEMA {SCHEMA}")
        for name, (ddl, rows, _src) in TABLES.items():
            cur.execute(f"CREATE TABLE {SCHEMA}.{name} ({ddl})")
            cols = _columns(ddl)
            n = 0
            with cur.copy(f"COPY {SCHEMA}.{name} ({', '.join(cols)}) FROM STDIN") as cp:
                for r in rows(raw):
                    cp.write_row(r)
                    n += 1
            counts[name] = n
            log(f"  {name:<22} {n:>8} rows")
        cur.execute(f"ANALYZE")
        # The read-only role the model's SQL runs as.
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,))
        if not cur.fetchone():
            cur.execute(f"CREATE ROLE {READER} NOLOGIN")
        cur.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {READER}")
        cur.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMA} TO {READER}")
        cur.execute("SELECT current_user")
        me = cur.fetchone()[0]
        cur.execute(f"GRANT {READER} TO {me}")
        cur.execute(f"CREATE TABLE {SCHEMA}._load_info (key text PRIMARY KEY, value text)")
        cur.execute(f"REVOKE ALL ON {SCHEMA}._load_info FROM {READER}")
        cur.execute(f"INSERT INTO {SCHEMA}._load_info VALUES ('tables_version', %s)",
                    (tables_version(root),))
    return counts


def tables_version(root: Path) -> str:
    """Hash of this loader's code. The frozen answers name the version they
    came from, so a changed loader is caught before it gives wrong grades."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def loaded_version() -> str | None:
    with connect() as con, con.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", (f"{SCHEMA}._load_info",))
        if cur.fetchone()[0] is None:
            return None
        cur.execute(f"SELECT value FROM {SCHEMA}._load_info WHERE key = 'tables_version'")
        r = cur.fetchone()
        return r[0] if r else None


def schema_text(sample_rows: int = 2, max_value_chars: int = 40) -> str:
    """What the model sees: each table, its columns and types, and a few
    sample rows. This is the same text describe_schema will return."""
    out = []
    with connect() as con, con.cursor() as cur:
        for name, (ddl, _rows, _src) in TABLES.items():
            cols = [" ".join(c.split()[:2]).replace(" PRIMARY", "") for c in " ".join(ddl.split()).split(", ")]
            out.append(f"TABLE {name} ({', '.join(cols)})")
            if sample_rows:
                cur.execute(f"SELECT * FROM {SCHEMA}.{name} TABLESAMPLE SYSTEM (5) REPEATABLE (7) "
                            f"LIMIT {sample_rows}")
                for r in cur.fetchall():
                    vals = [_short(v, max_value_chars) for v in r]
                    out.append("  e.g. " + " | ".join(vals))
    return "\n".join(out)


def _short(v, n: int) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, dt.datetime):
        v = v.isoformat(timespec="seconds")
    s = str(v)
    return s if len(s) <= n else s[: n - 3] + "..."
