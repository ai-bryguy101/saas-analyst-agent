"""JSON Lines: one JSON value per line (Zendesk exports, product events,
webhook delivery logs). Every line becomes one table row.

Quirks handled:
  * a cut-off last line (export killed mid-write): the good lines are kept,
    the fragment is noted and shown as one "fragment" block
  * schema drift between lines: the table has the union of columns
  * epoch timestamps in seconds, milliseconds or microseconds in one field:
    a normalised "<field>_utc" column and a "<field>_unit" column sit next
    to the raw value
  * product events schema v1 (ts epoch-ms, account_id, event) and v2
    (event_time ISO, tenant_id, event_name): common columns time_utc,
    tenant and event_type are added; the raw columns stay
  * exact duplicate lines (redelivered events): "_duplicate_of" names the
    first copy
  * lists of {"id", "value"} pairs (Zendesk custom_fields) also give one
    column per id: custom_fields.360004417231"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MIN = datetime(1990, 1, 1, tzinfo=timezone.utc)
_MAX = datetime(2100, 1, 1, tzinfo=timezone.utc)


# ---- time helpers (also used by columnar.py) --------------------------------

def iso_utc(dt: datetime) -> str:
    """One fixed format for every derived UTC column, so text sorts as time."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def epoch_unit(v) -> str | None:
    """Guess the unit of an epoch number by its size: s, ms, us or ns."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        return None
    a = abs(v)
    if a < 1e11:
        return "s"
    if a < 1e14:
        return "ms"
    if a < 1e17:
        return "us"
    return "ns"


def epoch_to_dt(v, unit: str | None = None) -> datetime | None:
    """Epoch number -> aware UTC datetime, or None when out of a sane range."""
    unit = unit or epoch_unit(v)
    if unit is None:
        return None
    if isinstance(v, float):
        us = round(v * {"s": 1e6, "ms": 1e3, "us": 1, "ns": 1e-3}[unit])
    else:
        us = {"s": v * 1_000_000, "ms": v * 1000, "us": v, "ns": v // 1000}[unit]
    try:
        dt = EPOCH + timedelta(microseconds=us)
    except OverflowError:
        return None
    return dt if _MIN <= dt < _MAX else None


_ISO = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)?$")


def parse_iso(s: str) -> datetime | None:
    if not isinstance(s, str) or not _ISO.match(s):
        return None
    t = s.replace(" ", "T", 1)
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)\.(\d+)(.*)$", t)
    if m:                                   # Python wants 3 or 6 fraction digits
        t = m.group(1) + "." + (m.group(2) + "000000")[:6] + m.group(3)
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---- flattening -------------------------------------------------------------

def _scalar(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _is_id_value_list(v) -> bool:
    return bool(v) and isinstance(v, list) and all(
        isinstance(x, dict) and "id" in x and "value" in x and len(x) <= 3
        and not isinstance(x["id"], (dict, list)) for x in v)


def flat_record(obj, prefix: str = "", out: dict | None = None, depth: int = 0) -> dict:
    """Dicts become dotted columns; lists stay one column as JSON text (a
    list column with a varying number of [i] columns is useless in SQL);
    lists of {"id", "value"} also give one column per id."""
    out = {} if out is None else out
    if isinstance(obj, dict) and depth < 20:
        if not obj and prefix:
            out[prefix] = None
        for k, v in obj.items():
            flat_record(v, f"{prefix}.{k}" if prefix else str(k), out, depth + 1)
    elif isinstance(obj, list):
        key = prefix or "value"
        out[key] = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        if _is_id_value_list(obj):
            for x in obj:
                v = x["value"]
                out[f"{key}.{x['id']}"] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else _scalar(v)
    elif isinstance(obj, dict):
        out[prefix or "value"] = json.dumps(obj, ensure_ascii=False)
    else:
        out[prefix or "value"] = _scalar(obj)
    return out


# ---- event-shape unification ------------------------------------------------

_TIME_KEYS = ("event_time", "ts", "timestamp", "time", "occurred_at")
_TENANT_KEYS = ("tenant_id", "account_id", "tenant", "account")
_EVENT_KEYS = ("event_name", "event", "event_type")
_EPOCH_NAME = re.compile(r"(^|[._])(ts|timestamp|time|created|updated|epoch)$|_(ts|ms|us|epoch|time)$", re.I)


def _add_epoch_columns(rec: dict, units: dict) -> None:
    """Numeric timestamp fields: add <k>_utc and <k>_unit next to the raw."""
    for k in list(rec):
        v = rec[k]
        if isinstance(v, (int, float)) and not isinstance(v, bool) and _EPOCH_NAME.search(k):
            unit = epoch_unit(v)
            if k.endswith("_ms"):
                unit = "ms"
            elif k.endswith("_us"):
                unit = "us"
            dt = epoch_to_dt(v, unit)
            if dt is None:
                continue
            rec[f"{k}_utc"] = iso_utc(dt)
            rec[f"{k}_unit"] = unit
            units[unit] = units.get(unit, 0) + 1


def _unify_event(rec: dict, stats: dict) -> None:
    """Event logs that renamed their fields over time get common columns."""
    tenant = next((k for k in _TENANT_KEYS if k in rec), None)
    event = next((k for k in _EVENT_KEYS if k in rec), None)
    if tenant is None or event is None:
        return
    tkey = next((k for k in _TIME_KEYS if k in rec), None)
    t = None
    if tkey is not None:
        v = rec[tkey]
        if isinstance(v, str):
            dt = parse_iso(v)
        else:
            dt = epoch_to_dt(v)
        t = iso_utc(dt) if dt else None
    rec["time_utc"] = t
    rec["tenant"] = rec.get(tenant)
    rec["event_type"] = rec.get(event)
    sig = f"{tkey or '-'}/{tenant}/{event}"
    stats[sig] = stats.get(sig, 0) + 1


# ---- reader -------------------------------------------------------------------

@reader
class JsonLinesReader(Reader):
    name = "jsonl"
    version = 1
    types = ("jsonl",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        records: list[dict] = []
        lines: list[str] = []
        bad: list[int] = []
        units: dict = {}
        shapes: dict = {}
        seen: dict = {}
        dups = 0
        nonobj = 0
        raw_lines = text.split("\n")
        last = len(raw_lines)
        while last > 0 and not raw_lines[last - 1].strip():
            last -= 1
        fragment = None
        for i in range(last):
            ln = raw_lines[i].strip().rstrip("\r")
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                if i == last - 1:
                    fragment = (i + 1, ln)
                else:
                    bad.append(i + 1)
                continue
            if not isinstance(obj, dict):
                nonobj += 1
                obj = {"value": obj}
            rec = flat_record(obj)
            _add_epoch_columns(rec, units)
            _unify_event(rec, shapes)
            first = seen.get(ln)
            if first is None:
                seen[ln] = i + 1
            else:
                rec["_duplicate_of"] = f"line {first}"
                dups += 1
            records.append(rec)
            lines.append(f"line {i + 1}")
        if not records:
            raise ReadError("jsonl: no line parses as JSON")
        seen.clear()

        cols: dict = {}
        for r in records:
            for k in r:
                if k not in cols:
                    cols[k] = None
        # keep each derived column right after its source column
        order = [k for k in ("time_utc", "tenant", "event_type") if k in cols]
        for k in cols:
            if k in ("time_utc", "tenant", "event_type"):
                continue
            if k.endswith(("_utc", "_unit")) and k.rsplit("_", 1)[0] in cols:
                continue
            order.append(k)
            for suf in ("_utc", "_unit"):
                if f"{k}{suf}" in cols:
                    order.append(f"{k}{suf}")
        t = Table("rows", order)
        for r, loc in zip(records, lines):
            t.add([r.get(c) for c in order], loc)

        quirks = []
        if fragment is not None:
            n, frag = fragment
            m = re.search(r'"id"\s*:\s*("?[\w-]+"?)', frag)
            idtxt = f" (starts a record with id {m.group(1)})" if m else ""
            out.notes.append(f"line {n} is cut off mid-record ({len(frag)} chars){idtxt}; skipped, the other lines are kept")
            quirks.append(f"last line {n} truncated{idtxt}")
            out.blocks.append(Block("fragment", frag[:2000], f"line {n}",
                                    fields={"chars": len(frag)}, tags=["truncated"]))
            t.tags.append("truncated-export")
        if bad:
            out.notes.append(f"{len(bad)} lines are not valid JSON and were skipped: lines {bad[:10]}")
            quirks.append(f"{len(bad)} unparsable lines")
        if nonobj:
            quirks.append(f"{nonobj} lines are not JSON objects (kept in column 'value')")
        if dups:
            out.notes.append(f"{dups} lines are exact duplicates of an earlier line (column _duplicate_of)")
            quirks.append(f"{dups} exact duplicate lines")
            t.tags.append("duplicates")
        if units:
            u = ", ".join(f"{k} {v}" for k, v in sorted(units.items()))
            quirks.append(f"epoch timestamps by unit: {u} (normalised in *_utc columns)")
            for k in units:
                t.tags.append(f"epoch-{k}")
            if len(units) > 1:
                out.notes.append(f"epoch timestamps in mixed units ({u}); *_utc columns hold the normalised time")
        if len(shapes) > 1:
            s = "; ".join(f"{k}: {v}" for k, v in shapes.items())
            out.notes.append(f"event schema drift (time/tenant/event fields): {s}; unified in time_utc, tenant, event_type")
            quirks.append(f"schema drift: {s}")
            t.tags.append("schema-drift")
        out.tables.append(t)
        out.blocks.insert(0, Block("table_summary", _summary(path, t, quirks), "file",
                                   fields={"rows": len(t.rows), "columns": len(order)}, tags=list(t.tags)))
        return out


def _summary(path: str, t: Table, quirks: list[str]) -> str:
    cols = ", ".join(t.columns[:60]) + (f", ... ({len(t.columns)} columns)" if len(t.columns) > 60 else "")
    lines = [f"JSON Lines file {path.rsplit('/', 1)[-1]}: {len(t.rows)} records.", f"Columns: {cols}"]
    for c in ("time_utc", "created_at", "event_time", "ts_utc", "updated_at"):
        if c in t.columns:
            i = t.columns.index(c)
            vals = [r[i] for r in t.rows if isinstance(r[i], str)]
            if vals:
                lines.append(f"{c} range: {min(vals)} to {max(vals)}")
                break
    if quirks:
        lines.append("Quirks: " + "; ".join(quirks))
    return "\n".join(lines)
