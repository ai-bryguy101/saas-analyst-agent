"""Data lake formats: Parquet, Avro (Debezium change data capture) and
length-delimited protobuf streams described by a .proto file next to them.

All three give one table per file. Each row's locator is "row N" (Parquet),
"record N" (Avro, protobuf). Values become plain Python scalars; dates and
timestamps become ISO text with the raw number kept in a "<col>_raw" column."""
from __future__ import annotations

import datetime as _dt
import io
import json
import re
from decimal import Decimal
from pathlib import PurePosixPath

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, reader
from harness.parse.readers.jsonlines import EPOCH, epoch_to_dt, iso_utc

INT32_MAX = 2 ** 31 - 1


def _py(v):
    """Any value a columnar library hands back -> str/int/float/bool/None."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, _dt.datetime):
        return iso_utc(v) if v.tzinfo else v.isoformat()
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dt.timedelta):
        return v.total_seconds()
    if isinstance(v, Decimal):
        return float(v) if v == v.to_integral_value() or abs(v.as_tuple().exponent) <= 6 else str(v)
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).hex()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def hive_partitions(path: str) -> dict:
    """data/x/year=2025/month=07/part.parquet -> {"year": 2025, "month": 7}."""
    out = {}
    for part in PurePosixPath(path.replace("\\", "/")).parts[:-1]:
        m = re.fullmatch(r"([A-Za-z_][\w]*)=(.*)", part)
        if m:
            v = m.group(2)
            out[m.group(1)] = int(v) if re.fullmatch(r"-?\d+", v) else v
    return out


def _summary_block(text: str, t: Table, **fields) -> Block:
    return Block("table_summary", text, "file", fields={"rows": len(t.rows), "columns": len(t.columns), **fields},
                 tags=list(t.tags))


# =============================================================================== Parquet

@reader
class ParquetReader(Reader):
    name = "parquet"
    version = 1
    types = ("parquet",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        import pyarrow.parquet as pq
        try:
            pf = pq.ParquetFile(io.BytesIO(data))
        except Exception as e:
            raise ReadError(f"parquet: {e}")
        out = Parsed()
        schema = pf.schema_arrow
        meta = {k.decode("utf-8", "replace"): v.decode("utf-8", "replace")
                for k, v in (schema.metadata or {}).items() if not k.startswith(b"ARROW:")}
        schema_txt = ", ".join(f"{f.name} {f.type}" for f in schema)
        version = meta.get("schema_version")
        out.notes.append(f"schema{' v' + version if version else ''}: {schema_txt}")
        parts = hive_partitions(path)
        names = list(schema.names)
        clash = [k for k in parts if k in names]
        if clash:
            out.notes.append(f"partition keys {clash} are also data columns; the data column wins")
        extra = [k for k in parts if k not in names]
        t = Table("rows", names + extra)
        t.tags.append("parquet")
        if version:
            t.tags.append(f"schema-v{version}")
        if extra:
            t.tags.append("hive-partitioned")
        n = 0
        capped = {}
        int32_cols = {f.name for f in schema if str(f.type) == "int32"}
        for batch in pf.iter_batches(batch_size=50_000):
            cols = [batch.column(i).to_pylist() for i in range(batch.num_columns)]
            pvals = [parts[k] for k in extra]
            for vals in zip(*cols):
                row = [_py(v) for v in vals] + pvals
                n += 1
                t.add(row, f"row {n}")
                for c in int32_cols:
                    if vals[names.index(c)] == INT32_MAX:
                        capped[c] = capped.get(c, 0) + 1
        quirks = []
        if capped:
            msg = ", ".join(f"{c}: {k} rows" for c, k in capped.items())
            out.notes.append(f"int32 columns at their maximum 2147483647 (probably capped/overflowed): {msg}")
            quirks.append(f"values stuck at int32 max: {msg}")
            t.tags.append("int32-capped")
        out.tables.append(t)
        lines = [f"Parquet file {path.rsplit('/', 1)[-1]}: {n} rows, {pf.metadata.num_row_groups} row groups.",
                 f"Schema{' version ' + version if version else ''}: {schema_txt}"]
        if meta:
            lines.append("Metadata: " + ", ".join(f"{k}={v}" for k, v in meta.items()))
        if parts:
            lines.append("Partition: " + ", ".join(f"{k}={v}" for k, v in parts.items()) + " (added as columns)")
        for c in names:
            f = schema.field(c)
            if str(f.type).startswith(("date", "timestamp")):
                i = names.index(c)
                vals = [r[i] for r in t.rows if r[i] is not None]
                if vals:
                    lines.append(f"{c} range: {min(vals)} to {max(vals)}")
        if quirks:
            lines.append("Quirks: " + "; ".join(quirks))
        out.blocks.append(_summary_block("\n".join(lines), t, schema=schema_txt, schema_version=version, partition=parts))
        return out


# =============================================================================== Avro

def _logical_cols(schema, prefix: str = "", out: dict | None = None, named: dict | None = None) -> dict:
    """Dotted column -> logicalType for timestamp/date fields in an Avro schema."""
    out = {} if out is None else out
    named = {} if named is None else named
    if isinstance(schema, str):
        if schema in named:
            _logical_cols(named[schema], prefix, out, named)
        return out
    if isinstance(schema, list):
        for s in schema:
            _logical_cols(s, prefix, out, named)
        return out
    if not isinstance(schema, dict):
        return out
    if schema.get("type") == "record":
        if schema.get("name"):
            named[schema["name"]] = schema
            if schema.get("namespace"):
                named[f"{schema['namespace']}.{schema['name']}"] = schema
        for f in schema.get("fields", []):
            _logical_cols(f["type"], f"{prefix}.{f['name']}" if prefix else f["name"], out, named)
        return out
    lt = schema.get("logicalType")
    if lt and prefix:
        out[prefix] = lt
    elif isinstance(schema.get("type"), (dict, list)):
        _logical_cols(schema["type"], prefix, out, named)
    return out


_RAW_UNIT = {"timestamp-millis": "ms", "timestamp-micros": "us", "local-timestamp-millis": "ms",
             "local-timestamp-micros": "us"}


def _flat_avro(obj, prefix: str, out: dict, logical: dict) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _flat_avro(v, f"{prefix}.{k}" if prefix else k, out, logical)
        return
    if isinstance(obj, _dt.datetime) and prefix in logical:
        unit = _RAW_UNIT.get(logical[prefix], "us")
        aware = obj if obj.tzinfo else obj.replace(tzinfo=_dt.timezone.utc)
        us = (aware - EPOCH) // _dt.timedelta(microseconds=1)
        out[prefix] = iso_utc(aware)
        out[f"{prefix}_raw"] = us // 1000 if unit == "ms" else us
        return
    if isinstance(obj, _dt.date) and not isinstance(obj, _dt.datetime) and prefix in logical:
        out[prefix] = obj.isoformat()
        out[f"{prefix}_raw"] = (obj - _dt.date(1970, 1, 1)).days
        return
    if isinstance(obj, list):
        out[prefix] = json.dumps(obj, default=_py, ensure_ascii=False)
        return
    out[prefix] = _py(obj)


@reader
class AvroReader(Reader):
    name = "avro"
    version = 1
    types = ("avro",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        import fastavro
        try:
            rd = fastavro.reader(io.BytesIO(data))
            schema = rd.writer_schema
            codec = rd.metadata.get("avro.codec", "null")
        except Exception as e:
            raise ReadError(f"avro: {e}")
        logical = _logical_cols(schema)
        out = Parsed()
        recs, locs = [], []
        try:
            for i, rec in enumerate(rd, 1):
                flat: dict = {}
                _flat_avro(rec, "", flat, logical)
                recs.append(flat)
                locs.append(f"record {i}")
        except Exception as e:      # a damaged block: keep what was read
            out.notes.append(f"avro: stopped after {len(recs)} records: {type(e).__name__}: {e}")
        debezium = isinstance(schema, dict) and {f["name"] for f in schema.get("fields", [])} >= {"before", "after", "op"}
        ops: dict = {}
        changed: dict = {}
        transitions: dict = {}
        dup = 0
        snap = 0
        if debezium:
            seen = {}
            for flat, loc in zip(recs, locs):
                tags = []
                op = flat.get("op")
                ops[op] = ops.get(op, 0) + 1
                if op == "r":
                    tags.append("snapshot")
                    snap += 1
                for k in list(flat):
                    if k.startswith(("ts_ms", "source.ts_ms")) and isinstance(flat[k], int) and not k.endswith("_raw"):
                        dt = epoch_to_dt(flat[k], "ms")
                        if dt:
                            flat[f"{k}_utc"] = iso_utc(dt)
                lsn = flat.get("source.lsn")
                key = (lsn, op, flat.get("after.id") or flat.get("before.id")) if lsn is not None else None
                if key is not None:
                    if key in seen:
                        tags.append("replay-duplicate")
                        flat["_duplicate_of"] = seen[key]
                        dup += 1
                    else:
                        seen[key] = loc
                if op == "u" and "replay-duplicate" not in tags:
                    for k, v in flat.items():
                        if k.startswith("after.") and not k.endswith("_raw"):
                            b = flat.get("before." + k[6:], v)
                            if b != v and k[6:] not in ("updated_at",):
                                changed[k[6:]] = changed.get(k[6:], 0) + 1
                    bs, as_ = flat.get("before.status"), flat.get("after.status")
                    if bs != as_ and as_ is not None:
                        tr = f"{bs}->{as_}"
                        transitions[tr] = transitions.get(tr, 0) + 1
                flat["_tags"] = ",".join(tags) or None
        # columns: op first, then before.*, after.*, source.*, the rest
        cols: dict = {}
        for r in recs:
            for k in r:
                cols.setdefault(k, None)

        for k in [k for k in cols if cols and any(c.startswith(k + ".") for c in cols)]:
            if all(r.get(k) is None for r in recs):
                del cols[k]                 # a null union record (before/after) is not a column

        def rank(k):
            for i, p in enumerate(("op", "_tags", "_duplicate_of", "ts_ms", "after.", "before.", "source.")):
                if k == p or k.startswith(p):
                    return i
            return 9
        order = sorted(cols, key=lambda k: (rank(k), list(cols).index(k)))
        t = Table("rows", order)
        for r, loc in zip(recs, locs):
            t.add([r.get(c) for c in order], loc)
        t.tags.append("avro")
        if debezium:
            t.tags.append("cdc-debezium")
        if snap:
            t.tags.append("snapshot-rows")
        if dup:
            t.tags.append("replay-duplicates")
            out.notes.append(f"{dup} change events repeat an earlier event's source.lsn (connector replay); "
                             f"marked replay-duplicate in _tags")
        if any(v in ("timestamp-micros", "local-timestamp-micros") for v in logical.values()):
            out.notes.append("timestamp-micros fields (" + ", ".join(k for k, v in logical.items() if "micros" in v)
                             + ") kept raw in *_raw columns; ISO in the column itself")
        name = schema.get("name") if isinstance(schema, dict) else None
        if name and "." not in name and schema.get("namespace"):
            name = f"{schema['namespace']}.{name}"
        lines = [f"Avro file {path.rsplit('/', 1)[-1]}: {len(t.rows)} records, codec {codec}, schema {name or '?'}.",
                 "Columns: " + ", ".join(order)]
        if debezium:
            lines.append("Debezium change events. Ops: " + ", ".join(f"{k}={v}" for k, v in sorted(ops.items(), key=str))
                         + " (c=create, u=update, d=delete, r=snapshot read)")
            if snap:
                lines.append(f"{snap} snapshot rows (op=r).")
            if dup:
                lines.append(f"{dup} replayed duplicates (same source.lsn as an earlier event).")
            if changed:
                lines.append("Fields changed by updates (excluding replays): " + ", ".join(f"{k} {v}" for k, v in changed.items()))
            if transitions:
                lines.append("status transitions (excluding replays): " + ", ".join(f"{k} {v}" for k, v in transitions.items()))
        out.tables.append(t)
        out.blocks.append(_summary_block("\n".join(lines), t, codec=codec, ops=ops, replay_duplicates=dup,
                                         status_transitions=transitions))
        return out


# =============================================================================== protobuf

_SCALARS = {"double", "float", "int32", "int64", "uint32", "uint64", "sint32", "sint64", "fixed32", "fixed64",
            "sfixed32", "sfixed64", "bool", "string", "bytes"}


def parse_proto(text: str) -> dict:
    """A tiny .proto parser: {"Msg": {"fields": {num: (name, type, label, comment)},
    "package": ...}, ...}. Nested messages get "Outer.Inner" names; enums map
    to int; oneof members are plain fields; maps become JSON-ish bytes."""
    lines = text.splitlines()
    comments = {}
    clean = []
    for i, ln in enumerate(lines):
        m = re.search(r"//(.*)$", ln)
        if m:
            comments[i] = m.group(1).strip()
            ln = ln[:m.start()]
        clean.append(ln)
    src = "\n".join(clean)
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    pkg = re.search(r"\bpackage\s+([\w.]+)\s*;", src)
    msgs: dict = {}
    enums: set = set()
    stack: list[tuple[str, str]] = []           # (kind, name)
    tok = re.compile(r"\b(message|enum|oneof|service)\s+(\w+)\s*\{|\{|\}|"
                     r"(?:(repeated|optional|required)\s+)?(map\s*<[^>]+>|[\w.]+)\s+(\w+)\s*=\s*(\d+)[^;]*;")
    for m in tok.finditer(src):
        s = m.group(0)
        line_no = src.count("\n", 0, m.start())
        if m.group(1):
            kind, name = m.group(1), m.group(2)
            parents = [n for k, n in stack if k == "message"]
            full = ".".join(parents + [name])
            stack.append((kind, full if kind in ("message", "enum") else name))
            if kind == "message":
                msgs[full] = {"fields": {}, "line": line_no}
            elif kind == "enum":
                enums.add(full)
                enums.add(name)
        elif s == "{":
            stack.append(("block", ""))
        elif s == "}":
            if stack:
                stack.pop()
        elif m.group(5):
            cur = [n for k, n in stack if k == "message"]
            inside = [k for k, _ in stack]
            if not cur or "enum" in inside[-1:] or "service" in inside:
                continue
            typ = m.group(4)
            if typ.startswith("map"):
                typ = "bytes"
            num = int(m.group(6))
            end_line = src.count("\n", 0, m.end())
            msgs[cur[-1]]["fields"][num] = (m.group(5), typ, m.group(3) or "", comments.get(end_line, ""))
    for mname, md in msgs.items():
        for num, (fname, typ, label, com) in list(md["fields"].items()):
            short = typ.split(".")[-1]
            if typ in enums or short in enums:
                md["fields"][num] = (fname, "enum", label, com)
    return {"package": pkg.group(1) if pkg else "", "messages": msgs}


class _Wire(Exception):
    pass


def _varint(b: bytes, i: int) -> tuple[int, int]:
    shift = res = 0
    while True:
        if i >= len(b):
            raise _Wire("varint runs past the end")
        c = b[i]
        i += 1
        res |= (c & 0x7F) << shift
        if not c & 0x80:
            return res, i
        shift += 7
        if shift > 63:
            raise _Wire("varint too long")


def wire_fields(b: bytes) -> list[tuple[int, int, object]]:
    """Raw protobuf wire format -> [(field number, wire type, raw value)]."""
    out = []
    i = 0
    import struct
    while i < len(b):
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if num == 0 or num > 536870911:
            raise _Wire(f"bad field number {num}")
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            if i + 8 > len(b):
                raise _Wire("fixed64 past the end")
            v = struct.unpack_from("<Q", b, i)[0]
            i += 8
        elif wt == 2:
            n, i = _varint(b, i)
            if i + n > len(b):
                raise _Wire("length-delimited field past the end")
            v = b[i:i + n]
            i += n
        elif wt == 5:
            if i + 4 > len(b):
                raise _Wire("fixed32 past the end")
            v = struct.unpack_from("<I", b, i)[0]
            i += 4
        else:
            raise _Wire(f"unsupported wire type {wt}")
        out.append((num, wt, v))
    return out


def delimited_messages(data: bytes, limit: int | None = None) -> tuple[list[tuple[int, bytes]], int]:
    """Split a varint-length-delimited stream. Returns ([(offset, body)], end
    offset of the last complete message)."""
    msgs = []
    i = 0
    while i < len(data) and (limit is None or len(msgs) < limit):
        start = i
        try:
            n, j = _varint(data, i)
        except _Wire:
            break
        if j + n > len(data):
            break
        msgs.append((start, data[j:j + n]))
        i = j + n
    return msgs, i


def _signed(v: int, bits: int) -> int:
    return v - (1 << bits) if v >= 1 << (bits - 1) else v


def _decode_value(typ: str, wt: int, v, proto: dict, depth: int):
    import struct
    if wt == 0:
        if typ in ("int32", "int64", "enum"):
            return _signed(v, 64)
        if typ in ("sint32", "sint64"):
            return (v >> 1) ^ -(v & 1)
        if typ == "bool":
            return bool(v)
        return v
    if wt == 1:
        if typ == "double":
            return struct.unpack("<d", struct.pack("<Q", v))[0]
        if typ == "sfixed64":
            return _signed(v, 64)
        return v
    if wt == 5:
        if typ == "float":
            return struct.unpack("<f", struct.pack("<I", v))[0]
        if typ == "sfixed32":
            return _signed(v, 32)
        return v
    # wire type 2
    if typ == "string":
        return v.decode("utf-8", "replace")
    if typ == "bytes":
        return v.hex()
    msg = _find_msg(proto, typ)
    if msg is not None and depth < 20:
        return decode_message(v, msg, proto, depth + 1)
    # unknown length-delimited: text if it reads as text, else hex
    try:
        s = v.decode("utf-8")
        if all(c.isprintable() or c in "\r\n\t" for c in s):
            return s
    except UnicodeDecodeError:
        pass
    try:
        inner = wire_fields(v)
        if inner:
            return {f"field_{n}": (x.hex() if isinstance(x, bytes) else x) for n, _w, x in inner}
    except _Wire:
        pass
    return v.hex()


def _find_msg(proto: dict, typ: str):
    msgs = proto["messages"]
    if typ in msgs:
        return msgs[typ]
    pkg = proto.get("package", "")
    if pkg and typ.startswith(pkg + "."):
        return msgs.get(typ[len(pkg) + 1:])
    short = typ.split(".")[-1]
    hits = [m for k, m in msgs.items() if k.split(".")[-1] == short]
    return hits[0] if len(hits) == 1 else None


_PACKABLE = _SCALARS - {"string", "bytes"} | {"enum"}


def decode_message(body: bytes, msg: dict, proto: dict, depth: int = 0) -> dict:
    """Wire fields -> {field name: value}. Unknown numbers -> field_<n>."""
    import struct
    out: dict = {}
    for num, wt, v in wire_fields(body):
        spec = msg["fields"].get(num)
        if spec is None:
            key, typ, label = f"field_{num}", "", ""
            val = _decode_value("", wt, v, proto, depth)
        else:
            key, typ, label, _c = spec
            if wt == 2 and typ in _PACKABLE:            # packed repeated
                vals = []
                if typ in ("double", "fixed64", "sfixed64"):
                    for k in range(0, len(v) - len(v) % 8, 8):
                        vals.append(_decode_value(typ, 1, struct.unpack_from("<Q", v, k)[0], proto, depth))
                elif typ in ("float", "fixed32", "sfixed32"):
                    for k in range(0, len(v) - len(v) % 4, 4):
                        vals.append(_decode_value(typ, 5, struct.unpack_from("<I", v, k)[0], proto, depth))
                else:
                    j = 0
                    while j < len(v):
                        x, j = _varint(v, j)
                        vals.append(_decode_value(typ, 0, x, proto, depth))
                out.setdefault(key, []).extend(vals)
                continue
            val = _decode_value(typ, wt, v, proto, depth)
        if label == "repeated":
            out.setdefault(key, []).append(val)
        elif key in out and spec is None:
            prev = out[key]
            out[key] = (prev if isinstance(prev, list) else [prev]) + [val]
        else:
            out[key] = val                               # last one wins (proto rule)
    return out


def _pick_message(proto: dict, sample: list[bytes]) -> str | None:
    """The message type whose field numbers and wire types best fit the data."""
    wt_of = {"string": 2, "bytes": 2, "double": 1, "fixed64": 1, "sfixed64": 1, "float": 5, "fixed32": 5, "sfixed32": 5}
    best, best_score = None, 0.0
    for name, md in proto["messages"].items():
        if not md["fields"]:
            continue
        hit = tot = 0
        for body in sample:
            try:
                fs = wire_fields(body)
            except _Wire:
                return None
            for num, wt, _v in fs:
                tot += 1
                spec = md["fields"].get(num)
                if spec is None:
                    continue
                want = wt_of.get(spec[1], 0 if spec[1] in _PACKABLE else 2)
                if wt == want or (wt == 2 and spec[2] == "repeated"):
                    hit += 1
        score = hit / tot if tot else 0
        if score > best_score:
            best, best_score = name, score
    return best if best_score >= 0.6 else None


def _load_proto(path: str, ctx) -> tuple[dict, str] | None:
    for p in ctx.siblings(path, "*.proto"):
        try:
            proto = parse_proto(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if proto["messages"]:
            return proto, p.name
    return None


@reader
class ProtobufStreamReader(Reader):
    name = "protobuf_stream"
    version = 1
    types = ()
    family = "data"

    def claims(self, path: str, data: bytes, sniffed: str, ctx) -> bool:
        if sniffed != "binary" or len(data) < 2:
            return False
        loaded = _load_proto(path, ctx)
        if not loaded:
            return False
        head = data[:262144]
        msgs, end = delimited_messages(head, limit=200)
        if len(msgs) < 1:
            return False
        if len(data) <= len(head) and end != len(data):
            return False                                # small file: must parse to the last byte
        if len(data) > len(head) and len(msgs) < 3:
            return False
        try:
            for _o, b in msgs:
                wire_fields(b)
        except _Wire:
            return False
        return _pick_message(loaded[0], [b for _o, b in msgs[:50]]) is not None

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        loaded = _load_proto(path, ctx)
        if not loaded:
            raise ReadError("protobuf_stream: no .proto file next to the data")
        proto, proto_name = loaded
        msgs, end = delimited_messages(data)
        if not msgs:
            raise ReadError("protobuf_stream: no length-delimited messages")
        out = Parsed()
        if end != len(data):
            out.notes.append(f"{len(data) - end} trailing bytes after message {len(msgs)} do not form a complete message")
        mname = _pick_message(proto, [b for _o, b in msgs[:50]])
        if mname is None:
            raise ReadError(f"protobuf_stream: data does not match any message in {proto_name}")
        md = proto["messages"][mname]
        declared = [md["fields"][k][0] for k in sorted(md["fields"])]
        rows, locs = [], []
        bad = 0
        unknown: dict = {}
        for i, (off, body) in enumerate(msgs, 1):
            try:
                rec = decode_message(body, md, proto)
            except _Wire as e:
                bad += 1
                if bad <= 3:
                    out.notes.append(f"record {i} (offset {off}) does not decode: {e}")
                continue
            flat = {}
            for k, v in rec.items():
                if isinstance(v, dict):
                    for k2, v2 in v.items():
                        flat[f"{k}.{k2}"] = _py(v2)
                else:
                    flat[k] = _py(v)
                if k.startswith("field_"):
                    unknown[k] = unknown.get(k, 0) + 1
            rows.append(flat)
            locs.append(f"record {i}")
        # time columns: a declared int field named *_ms / *_us / ts gets a UTC column
        time_cols = {}
        for num, (fname, typ, _l, com) in md["fields"].items():
            if typ in ("int64", "uint64", "fixed64", "sfixed64", "int32", "uint32") and \
                    re.search(r"(^|_)(ts|time|timestamp)(_|$)|_(ms|us|millis|micros)$", fname):
                unit = "ms" if re.search(r"_(ms|millis)$", fname) else "us" if re.search(r"_(us|micros)$", fname) else None
                time_cols[fname] = unit
        cols: list[str] = []
        for name in declared:
            cols.append(name)
            if name in time_cols:
                cols.append(f"{name}_utc")
        extra = []
        for r in rows:
            for k in r:
                if k not in cols and k not in extra:
                    extra.append(k)
        cols += extra
        absent = {}
        t = Table(mname.split(".")[-1], cols)
        for r, loc in zip(rows, locs):
            for fname, unit in time_cols.items():
                v = r.get(fname)
                if isinstance(v, int):
                    dt = epoch_to_dt(v, unit)
                    r[f"{fname}_utc"] = iso_utc(dt) if dt else None
            for name in declared:
                if name not in r:
                    absent[name] = absent.get(name, 0) + 1
            t.add([r.get(c) for c in cols], loc)
        t.tags += ["protobuf", "length-delimited"]
        if unknown:
            t.tags.append("unknown-fields")
            out.notes.append("field numbers not in " + proto_name + ": "
                             + ", ".join(f"{k} in {v} records" for k, v in unknown.items()))
        if bad:
            out.notes.append(f"{bad} records failed to decode")
        out.tables.append(t)
        lines = [f"Protobuf stream {path.rsplit('/', 1)[-1]}: {len(rows)} {mname} messages "
                 f"(length-delimited), schema {proto_name}"
                 + (f" package {proto['package']}" if proto.get("package") else "") + ".",
                 "Fields: " + ", ".join(f"{md['fields'][k][0]}={k} {md['fields'][k][1]}" for k in sorted(md["fields"]))]
        for fname in time_cols:
            vals = [r.get(f"{fname}_utc") for r in rows if r.get(f"{fname}_utc")]
            if vals:
                lines.append(f"{fname} range (UTC): {min(vals)} to {max(vals)}")
        if absent:
            lines.append("Fields absent in some records: " + ", ".join(f"{k} ({v})" for k, v in absent.items()))
        if unknown:
            lines.append("Unknown field numbers (kept as field_<n>): " + ", ".join(f"{k} ({v})" for k, v in unknown.items()))
        out.blocks.append(_summary_block("\n".join(lines), t, message=mname, proto=proto_name))
        return out
