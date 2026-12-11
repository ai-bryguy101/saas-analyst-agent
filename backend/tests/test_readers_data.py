"""Readers of the "data" family: Parquet, Avro, protobuf streams, JSON Lines,
X12 EDI, HL7 v2, LDIF, iCalendar, vCard, WebVTT, draw.io and hOCR.
Run from the repo root:
    PYTHONPATH=backend python3 -m unittest tests.test_readers_data -v   (from backend/)
Small inputs are built as bytes in the test; one test per reader reads a real
file from data/raw and checks a known value (skipped when data/raw is absent)."""
from __future__ import annotations

import base64
import gzip
import io
import json
import struct
import tempfile
import unittest
import zlib
from datetime import date
from pathlib import Path
from urllib.parse import quote

from harness.parse.model import ReadError
from harness.parse.readers.base import ReadContext, load_readers

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"


def R(name):
    for r in load_readers():
        if r.name == name:
            return r
    raise KeyError(name)


def ctx(root: Path = ROOT) -> ReadContext:
    return ReadContext(root=root)


def rows(table) -> list[dict]:
    return [dict(zip(table.columns, r)) for r in table.rows]


def real(rel: str) -> bytes:
    p = RAW / rel
    if not p.exists():
        raise unittest.SkipTest(f"{rel} not generated")
    data = p.read_bytes()
    return gzip.decompress(data) if rel.endswith(".gz") else data


# =============================================================================== Parquet

class ParquetTests(unittest.TestCase):
    def _file(self, cols: dict, schema=None, meta=None) -> bytes:
        import pyarrow as pa
        import pyarrow.parquet as pq
        t = pa.Table.from_pydict(cols, schema=schema)
        if meta:
            t = t.replace_schema_metadata(meta)
        buf = io.BytesIO()
        pq.write_table(t, buf)
        return buf.getvalue()

    def test_rows_and_partitions(self):
        import pyarrow as pa
        data = self._file({"tenant_id": ["a", "b"], "usage_date": [date(2025, 7, 1), date(2025, 7, 2)],
                           "api_calls": [10, 20]},
                          schema=pa.schema([("tenant_id", pa.string()), ("usage_date", pa.date32()), ("api_calls", pa.int64())]),
                          meta={"schema_version": "2"})
        p = R("parquet").read(data, "lake/usage/year=2025/month=07/part-0.parquet", ctx())
        t = p.tables[0]
        self.assertEqual(t.columns, ["tenant_id", "usage_date", "api_calls", "year", "month"])
        self.assertEqual(t.rows, [["a", "2025-07-01", 10, 2025, 7], ["b", "2025-07-02", 20, 2025, 7]])
        self.assertEqual(t.lines, ["row 1", "row 2"])
        self.assertIn("schema-v2", t.tags)
        self.assertEqual(p.notes, ["schema v2: tenant_id string, usage_date date32[day], api_calls int64"])
        self.assertEqual(p.blocks[0].kind, "table_summary")
        self.assertIn("Partition: year=2025, month=7", p.blocks[0].text)

    def test_int32_cap_is_noted(self):
        import pyarrow as pa
        data = self._file({"api_calls": [5, 2 ** 31 - 1]}, schema=pa.schema([("api_calls", pa.int32())]))
        p = R("parquet").read(data, "x.parquet", ctx())
        self.assertIn("int32-capped", p.tables[0].tags)
        self.assertTrue(any("2147483647" in n for n in p.notes))

    def test_garbage_raises(self):
        with self.assertRaises(ReadError):
            R("parquet").read(b"PAR1 not really", "x.parquet", ctx())

    def test_real_march_2026(self):
        rel = "datalake/usage_daily/year=2026/month=03/part-00000.snappy.parquet"
        p = R("parquet").read(real(rel), "data/raw/" + rel, ctx())
        total = sum(r["api_calls"] for r in rows(p.tables[0]) if r["tenant_id"] == "marrow-freight")
        self.assertEqual(total, 26515103)                      # GF28
        self.assertIn("mobile_sessions", p.tables[0].columns)


# =============================================================================== Avro

AVRO_SCHEMA = {
    "type": "record", "name": "Envelope", "namespace": "t.public.subs",
    "fields": [
        {"name": "before", "type": ["null", {"type": "record", "name": "Value", "fields": [
            {"name": "id", "type": "string"}, {"name": "status", "type": "string"},
            {"name": "updated_at", "type": {"type": "long", "logicalType": "timestamp-micros"}}]}], "default": None},
        {"name": "after", "type": ["null", "Value"], "default": None},
        {"name": "source", "type": {"type": "record", "name": "Source", "fields": [
            {"name": "lsn", "type": ["null", "long"]}, {"name": "ts_ms", "type": "long"}]}},
        {"name": "op", "type": "string"}]}


def avro_bytes(records) -> bytes:
    import fastavro
    buf = io.BytesIO()
    fastavro.writer(buf, fastavro.parse_schema(AVRO_SCHEMA), records, codec="deflate")
    return buf.getvalue()


class AvroTests(unittest.TestCase):
    def test_debezium_flatten_snapshot_and_replay(self):
        v1 = {"id": "s1", "status": "active", "updated_at": 1735689600000000}
        v2 = {"id": "s1", "status": "canceled", "updated_at": 1735776000000000}
        recs = [{"before": None, "after": v1, "source": {"lsn": 10, "ts_ms": 1735689600000}, "op": "r"},
                {"before": v1, "after": v2, "source": {"lsn": 11, "ts_ms": 1735776000000}, "op": "u"},
                {"before": v1, "after": v2, "source": {"lsn": 11, "ts_ms": 1735776000000}, "op": "u"}]
        p = R("avro").read(avro_bytes(recs), "cdc/2025-01.avro", ctx())
        t = p.tables[0]
        self.assertNotIn("before", t.columns)
        rs = rows(t)
        self.assertEqual(rs[0]["op"], "r")
        self.assertEqual(rs[0]["_tags"], "snapshot")
        self.assertIsNone(rs[0]["before.id"])
        self.assertEqual(rs[1]["after.status"], "canceled")
        self.assertEqual(rs[1]["after.updated_at"], "2025-01-02T00:00:00.000000Z")
        self.assertEqual(rs[1]["after.updated_at_raw"], 1735776000000000)
        self.assertEqual(rs[1]["source.ts_ms_utc"], "2025-01-02T00:00:00.000000Z")
        self.assertEqual(rs[2]["_tags"], "replay-duplicate")
        self.assertEqual(rs[2]["_duplicate_of"], "record 2")
        self.assertEqual(t.lines, ["record 1", "record 2", "record 3"])
        self.assertIn("status transitions (excluding replays): active->canceled 1", p.blocks[0].text)

    def test_plain_record(self):
        import fastavro
        schema = fastavro.parse_schema({"type": "record", "name": "R", "fields": [
            {"name": "a", "type": "int"}, {"name": "b", "type": {"type": "array", "items": "string"}}]})
        buf = io.BytesIO()
        fastavro.writer(buf, schema, [{"a": 1, "b": ["x", "y"]}])
        p = R("avro").read(buf.getvalue(), "r.avro", ctx())
        self.assertEqual(p.tables[0].columns, ["a", "b"])
        self.assertEqual(rows(p.tables[0])[0]["b"], '["x", "y"]')

    def test_real_cancellations(self):
        canceled = 0
        for m in range(1, 13):
            rel = f"datalake/cdc/billing.public.subscriptions/2025-{m:02d}.avro"
            p = R("avro").read(real(rel), rel, ctx())
            canceled += sum(1 for r in rows(p.tables[0]) if r["op"] == "u" and r["after.status"] == "canceled"
                            and r["before.status"] != "canceled" and r["_tags"] != "replay-duplicate")
        self.assertEqual(canceled, 125)                         # GF29


# =============================================================================== protobuf

PROTO = """syntax = "proto3";
package demo.v1;
// one message per record
message Event {
  int64  ts_ms   = 1;   // epoch millis
  string actor   = 2;
  uint32 status  = 3;
  repeated int32 codes = 4;
  sint32 delta   = 5;
}
"""


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fld(num, val, wt=None):
    if isinstance(val, bytes):
        return varint(num << 3 | 2) + varint(len(val)) + val
    if isinstance(val, str):
        return fld(num, val.encode())
    return varint(num << 3) + varint(val)


def stream(*msgs: bytes) -> bytes:
    return b"".join(varint(len(m)) + m for m in msgs)


class ProtobufTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "audit").mkdir()
        (self.root / "audit" / "event.proto").write_text(PROTO)

    def tearDown(self):
        self.tmp.cleanup()

    def test_decode_with_unknown_and_packed(self):
        m1 = fld(1, 1735689600123) + fld(2, "alice") + fld(3, 200) + fld(4, varint(7) + varint(9)) + fld(5, 3)  # zigzag(-2)=3
        m2 = fld(1, 1735689601000) + fld(2, "svc:bot") + fld(3, 500) + fld(9, "added later")
        data = stream(m1, m2)
        r = R("protobuf_stream")
        self.assertTrue(r.claims("audit/a.binpb", data, "binary", ctx(self.root)))
        p = r.read(data, "audit/a.binpb", ctx(self.root))
        t = p.tables[0]
        self.assertEqual(t.name, "Event")
        self.assertEqual(t.columns, ["ts_ms", "ts_ms_utc", "actor", "status", "codes", "delta", "field_9"])
        self.assertEqual(t.rows[0], [1735689600123, "2025-01-01T00:00:00.123000Z", "alice", 200, "[7, 9]", -2, None])
        self.assertEqual(t.rows[1], [1735689601000, "2025-01-01T00:00:01.000000Z", "svc:bot", 500, None, None, "added later"])
        self.assertEqual(t.lines, ["record 1", "record 2"])
        self.assertIn("unknown-fields", t.tags)

    def test_claims_needs_proto_and_valid_stream(self):
        r = R("protobuf_stream")
        good = stream(fld(1, 5) + fld(2, "x"))
        self.assertFalse(r.claims("elsewhere/a.bin", good, "binary", ctx(self.root)))      # no .proto
        self.assertFalse(r.claims("audit/a.bin", b"\x05\xff\xff\xff\xff\xff\x00", "binary", ctx(self.root)))
        self.assertFalse(r.claims("audit/a.bin", good, "text", ctx(self.root)))

    def test_cut_off_tail_noted(self):
        data = stream(fld(1, 5) + fld(2, "x")) + b"\x09\x08"
        p = R("protobuf_stream").read(data, "audit/a.binpb", ctx(self.root))
        self.assertEqual(len(p.tables[0].rows), 1)
        self.assertTrue(any("trailing bytes" in n for n in p.notes))

    def test_real_export_calls(self):
        rel = "datalake/api_audit/audit-2025-03.binpb"
        data = real(rel)
        r = R("protobuf_stream")
        self.assertTrue(r.claims("data/raw/" + rel, data, "binary", ctx()))
        p = r.read(data, "data/raw/" + rel, ctx())
        hits = [x for x in rows(p.tables[0]) if x["path"] == "/v2/export/customers" and x["src_ip"].startswith("198.51.100.")]
        self.assertEqual([x["ts_ms_utc"][:19] for x in hits],
                         ["2025-03-01T22:41:07", "2025-03-05T23:05:52", "2025-03-08T01:12:30"])   # GF30


# =============================================================================== JSON Lines

class JsonlTests(unittest.TestCase):
    def test_truncated_last_line_and_union(self):
        data = (b'{"id":1,"tags":["a"],"custom_fields":[{"id":77,"value":true}]}\n'
                b'{"id":2,"extra":{"k":"v"}}\n'
                b'{"id":3,"subj')
        p = R("jsonl").read(data, "t.jsonl", ctx())
        t = p.tables[0]
        self.assertEqual(t.columns, ["id", "tags", "custom_fields", "custom_fields.77", "extra.k"])
        self.assertEqual(t.rows, [[1, '["a"]', '[{"id":77,"value":true}]', True, None], [2, None, None, None, "v"]])
        self.assertEqual(t.lines, ["line 1", "line 2"])
        self.assertIn("truncated-export", t.tags)
        self.assertEqual(p.blocks[1].kind, "fragment")
        self.assertEqual(p.blocks[1].locator, "line 3")
        self.assertTrue(p.notes[0].startswith("line 3 is cut off mid-record"))

    def test_epoch_units_normalised(self):
        data = (b'{"ts":1704067200.5,"tenant":"a","event":"x"}\n'
                b'{"ts":1716200000000,"tenant":"a","event":"x"}\n'
                b'{"ts":1726500000000000,"tenant":"b","event":"y"}\n')
        p = R("jsonl").read(data, "wh.jsonl", ctx())
        rs = rows(p.tables[0])
        self.assertEqual([r["ts_unit"] for r in rs], ["s", "ms", "us"])
        self.assertEqual(rs[0]["ts_utc"], "2024-01-01T00:00:00.500000Z")
        self.assertEqual(rs[1]["ts_utc"], "2024-05-20T10:13:20.000000Z")
        self.assertEqual(rs[2]["ts_utc"], "2024-09-16T15:20:00.000000Z")
        self.assertEqual(rs[2]["time_utc"], rs[2]["ts_utc"])
        self.assertEqual(rs[0]["ts"], 1704067200.5)                  # raw kept
        self.assertEqual(p.tables[0].tags, ["epoch-s", "epoch-ms", "epoch-us"])

    def test_product_event_schemas_unified_and_duplicates(self):
        v1 = b'{"ts":1646092799000,"event":"login","account_id":"acme","v":1}'
        v2 = b'{"event_time":"2022-03-01T00:00:01.000Z","event_name":"login","tenant_id":"acme","actor":{"id":"u1"}}'
        p = R("jsonl").read(v1 + b"\n" + v2 + b"\n" + v2 + b"\n", "ev.jsonl", ctx())
        rs = rows(p.tables[0])
        self.assertEqual(p.tables[0].columns[:3], ["time_utc", "tenant", "event_type"])
        self.assertEqual([(r["time_utc"], r["tenant"], r["event_type"]) for r in rs],
                         [("2022-02-28T23:59:59.000000Z", "acme", "login"),
                          ("2022-03-01T00:00:01.000000Z", "acme", "login"),
                          ("2022-03-01T00:00:01.000000Z", "acme", "login")])
        self.assertEqual(rs[1]["actor.id"], "u1")
        self.assertEqual(rs[0]["account_id"], "acme")
        self.assertEqual(rs[2]["_duplicate_of"], "line 2")
        self.assertIn("schema-drift", p.tables[0].tags)

    def test_not_json_raises(self):
        with self.assertRaises(ReadError):
            R("jsonl").read(b"hello\nworld\n", "x.jsonl", ctx())

    def test_real_zendesk_and_webhooks(self):
        rel = "support_zendesk_2020-2026/tickets_2024_part2.jsonl"
        p = R("jsonl").read(real(rel), rel, ctx())
        self.assertIn("truncated-export", p.tables[0].tags)
        self.assertIn("custom_fields.360004417231", p.tables[0].columns)
        rel = "webhooks/delivery_log_2024.jsonl.gz"
        p = R("jsonl").read(real(rel), rel, ctx())
        fails: dict = {}
        for r in rows(p.tables[0]):
            if not 200 <= r["status"] < 300:
                fails[r["ts_utc"][:10]] = fails.get(r["ts_utc"][:10], 0) + 1
        self.assertEqual(max(fails, key=fails.get), "2024-08-14")      # GF47


# =============================================================================== X12

EDI = ("ISA*00*          *00*          *ZZ*10016          *ZZ*BRINDLECOVE    *200512*1200*U*00401*000000957*0*P*>~"
       "GS*PO*10016*BRINDLECOVE*20200512*1200*1*X*004010~ST*850*0001~BEG*00*SA*PO465725**20200512~"
       "N1*BY*TRI-COUNTY PUBLIC WORKS~PO1*1*55*EA*35.00**VP*OPS-CLOUD-PRO~PO1*2*2*EA*10.50**VP*ADDON~CTT*2~SE*7*0001~"
       "GE*1*1~IEA*1*000000957~")


class EdiTests(unittest.TestCase):
    def test_850(self):
        p = R("edi_x12").read(EDI.encode(), "850.edi", ctx())
        self.assertEqual(len(p.blocks), 1)
        b = p.blocks[0]
        self.assertEqual(b.locator, "segments 3-9")
        self.assertEqual(b.fields["po_number"], "PO465725")
        self.assertEqual(b.fields["po_date"], "2020-05-12")
        self.assertEqual(b.fields["buyer_name"], "TRI-COUNTY PUBLIC WORKS")
        self.assertEqual(b.fields["total_amount"], 1946.0)
        self.assertIn("Purchase order PO465725, dated 2020-05-12, Original, Stand-alone order", b.text)
        self.assertIn("Line 1: 55 EA at 35.00 = 1,925.00, vendor part OPS-CLOUD-PRO", b.text)
        t = p.tables[0]
        self.assertEqual(t.rows[1], ["PO465725", "2020-05-12", "0001", "2", 2, "EA", 10.5, 21.0, None, "VP:ADDON",
                                     "TRI-COUNTY PUBLIC WORKS"])
        self.assertEqual(t.lines, ["segment 6", "segment 7"])
        self.assertEqual(p.notes, [])

    def test_other_separators_and_newlines(self):
        edi = EDI.replace("*", "|").replace("~", "'\r\n").replace("|>'", "|:'")
        p = R("edi_x12").read(edi.encode(), "850.edi", ctx())
        self.assertEqual(p.blocks[0].fields["po_number"], "PO465725")
        self.assertEqual(len(p.tables[0].rows), 2)

    def test_bad_se_count_noted(self):
        p = R("edi_x12").read(EDI.replace("SE*7", "SE*9").encode(), "850.edi", ctx())
        self.assertTrue(any("says 9 segments, found 7" in n for n in p.notes))

    def test_real(self):
        p = R("edi_x12").read(real("integrations/edi/850_10016_20200512.edi"), "x.edi", ctx())
        self.assertEqual(p.blocks[0].fields["po_number"], "PO465725")      # GF20 old PO


# =============================================================================== HL7

def hl7(ctrl, ev, when, visit, struct_="ADT_A03"):
    return ("\x0b" + "\r".join([f"MSH|^~\\&|EPIC|STB|OPS|BC|{when}||ADT^{ev}^{struct_}|{ctrl}|P|2.5",
                                f"EVN|{ev}|{when}", "PID|1||MRN1^^^STB^MR||Doe^Jane||19700101|F",
                                f"PV1|1|I|4W^401^A^MAIN|||||||MED|||||||||{visit}"]) + "\r\x1c\r")


class Hl7Tests(unittest.TestCase):
    def test_resend_and_cancel(self):
        data = (hl7("100", "A03", "20240115072335", "V1") + hl7("100", "A03", "20240115072335", "V1")
                + hl7("101", "A13", "20240115080000", "V1", "ADT_A01")).encode()
        p = R("hl7_v2").read(data, "adt.hl7", ctx())
        msgs = [b for b in p.blocks if b.kind == "message"]
        self.assertEqual([b.locator for b in msgs], ["message 1", "message 2", "message 3"])
        self.assertEqual(msgs[0].fields["control_id"], "100")
        self.assertEqual(msgs[0].fields["event"], "A03")
        self.assertEqual(msgs[0].fields["message_time"], "2024-01-15T07:23:35")
        self.assertEqual(msgs[0].fields["patient_name"], "Doe, Jane")
        self.assertEqual(msgs[0].fields["location"], "4W 401 A MAIN")
        self.assertEqual(msgs[0].fields["visit_number"], "V1")
        self.assertEqual(msgs[1].tags, ["hl7", "hl7-A03", "resend"])
        self.assertEqual(msgs[1].fields["resend_of"], "message 1")
        self.assertEqual(msgs[2].tags, ["hl7", "hl7-A13", "cancel"])
        self.assertEqual(msgs[2].fields["cancels_message"], "message 1")
        self.assertEqual(p.blocks[0].fields["resends"], 1)
        self.assertEqual(len(p.tables[0].rows), 3)

    def test_unframed_newlines(self):
        data = hl7("1", "A01", "2024", "V9").strip("\x0b\x1c\r").replace("\r", "\n") + "\n"
        p = R("hl7_v2").read(data.encode(), "x.hl7", ctx())
        self.assertEqual([b.fields.get("event") for b in p.blocks if b.kind == "message"], ["A01"])

    def test_real_jan15(self):
        p = R("hl7_v2").read(real("integrations/hl7_stbrigids/ADT_20240115.hl7"), "x.hl7", ctx())
        msgs = [b for b in p.blocks if b.kind == "message"]
        a03 = {b.fields["control_id"] for b in msgs if b.fields["event"] == "A03"}
        a13 = [b for b in msgs if "cancel" in b.tags]
        self.assertEqual(len(a03) - len(a13), 43)                          # GF38: 46 discharges - 3 cancels
        self.assertEqual(sum("resend" in b.tags for b in msgs), 5)


# =============================================================================== LDIF

def sid(rid):
    subs = [21, 3623811015, 3361044348, 30300820, rid]
    return struct.pack("<BB", 1, len(subs)) + (5).to_bytes(6, "big") + b"".join(struct.pack("<I", s) for s in subs)


class LdifTests(unittest.TestCase):
    def test_entries_folding_base64(self):
        b64 = base64.b64encode(sid(1128)).decode()
        desc = base64.b64encode("Café team".encode()).decode()
        data = (f"version: 1\n\n# comment\ndn: CN=Yuki Tanaka,OU=Disabled Users,DC=corp,DC=ex\nobjectClass: top\n"
                f"objectClass: user\ncn: Yuki Tanaka\nobjectSid:: {b64}\nuserAccountControl: 514\n"
                f"title: Data\n base Admin\nwhenCreated: 20100816120000.0Z\n\n"
                f"dn: CN=Ann Lee,OU=Sales,DC=corp,DC=ex\ncn: Ann Lee\ndescription:: {desc}\n").encode()
        p = R("ldif").read(data, "ad.ldif", ctx())
        recs = [b for b in p.blocks if b.kind == "record"]
        self.assertEqual(len(recs), 2)
        y = recs[0]
        self.assertEqual(y.locator, "lines 4-12")
        self.assertEqual(y.fields["objectSid"], "S-1-5-21-3623811015-3361044348-30300820-1128")
        self.assertEqual(y.fields["objectSid_base64"], b64)
        self.assertEqual(y.fields["objectClass"], ["top", "user"])
        self.assertEqual(y.fields["title"], "Database Admin")
        self.assertEqual(y.fields["whenCreated"], "2010-08-16T12:00:00Z")
        self.assertEqual(y.fields["userAccountControl_flags"], "ACCOUNTDISABLE, NORMAL_ACCOUNT")
        self.assertEqual(y.tags, ["directory-entry", "base64", "sid", "disabled-ou", "account-disabled"])
        self.assertEqual(recs[1].fields["description"], "Café team")
        t = p.tables[0]
        self.assertEqual(t.lines, ["line 4", "line 14"])
        self.assertEqual(rows(t)[0]["objectClass"], "top; user")

    def test_empty_raises(self):
        with self.assertRaises(ReadError):
            R("ldif").read(b"version: 1\n\n", "x.ldif", ctx())

    def test_real(self):
        p = R("ldif").read(real("it_ops/ad_export/ad_users_2019-11-04.ldif"), "x.ldif", ctx())
        y = [b for b in p.blocks if b.fields.get("sAMAccountName") == "ytanaka"][0]
        self.assertIn("disabled-ou", y.tags)                                # GF31
        self.assertTrue(y.fields["objectSid"].startswith("S-1-5-21-3623811015-"))


# =============================================================================== iCalendar

ICS = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-WR-CALNAME:Pricing\r\nBEGIN:VTIMEZONE\r\nTZID:Eastern Standard Time\r\n"
       "END:VTIMEZONE\r\nBEGIN:VEVENT\r\nUID:u1\r\nDTSTART;TZID=Eastern Standard Time:20220906T100000\r\n"
       "DTEND;TZID=Eastern Standard Time:20220906T110000\r\nRRULE:FREQ=MONTHLY;UNTIL=20240630T235959Z;BYDAY=1TU\r\n"
       "EXDATE;TZID=Eastern Standard Time:20230103T100000,20230704T100000\r\nSUMMARY:Pricing Committee (mon\r\n"
       " thly)\r\nDESCRIPTION:Discounts over 15%\\, price book\\nPre-read Friday\r\nEND:VEVENT\r\n"
       "BEGIN:VEVENT\r\nUID:u1\r\nRECURRENCE-ID;TZID=Eastern Standard Time:20231107T100000\r\n"
       "DTSTART;TZID=Eastern Standard Time:20231107T100000\r\nSTATUS:CANCELLED\r\nSUMMARY:Canceled: Pricing\r\n"
       "END:VEVENT\r\nBEGIN:VEVENT\r\nDTSTART;VALUE=DATE:20240704\r\nSUMMARY:Holiday\r\nEND:VEVENT\r\n"
       "BEGIN:VEVENT\r\nDTSTART:20240101T140000\r\nDURATION:PT45M\r\nSUMMARY:Floating\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class IcsTests(unittest.TestCase):
    def test_events(self):
        p = R("icalendar").read(ICS.encode(), "c.ics", ctx())
        self.assertEqual(len(p.blocks), 4)
        a, b, c, d = p.blocks
        self.assertEqual(a.locator, "lines 7-16")
        self.assertEqual(a.fields["summary"], "Pricing Committee (monthly)")
        self.assertEqual(a.fields["start"], "2022-09-06T10:00:00")
        self.assertEqual(a.fields["start_tzid"], "Eastern Standard Time")
        self.assertEqual(a.fields["tz_iana"], "America/New_York")
        self.assertEqual(a.fields["exdates"], ["2023-01-03T10:00:00", "2023-07-04T10:00:00"])
        self.assertEqual(a.fields["rrule_text"], "monthly on the 1st Tuesday, until 2024-06-30T23:59:59Z")
        self.assertEqual(a.fields["description"], "Discounts over 15%, price book\nPre-read Friday")
        self.assertEqual(a.tags, ["calendar-event", "windows-tzid", "recurring", "exdates"])
        self.assertEqual(b.fields["recurrence_id"], "2023-11-07T10:00:00")
        self.assertIn("cancelled-override", b.tags)
        self.assertEqual(c.fields["start"], "2024-07-04")
        self.assertIn("all-day", c.tags)
        self.assertEqual(d.fields["end"], "2024-01-01T14:45:00")
        self.assertIn("floating-time", d.tags)
        self.assertTrue(any("Eastern Standard Time -> America/New_York" in n for n in p.notes))

    def test_real(self):
        p = R("icalendar").read(real("calendars/pricing_committee_export_2024-06-30.ics"), "x.ics", ctx())
        self.assertEqual(sum("cancelled-override" in b.tags for b in p.blocks), 1)     # GF22
        self.assertEqual(len(p.blocks[0].fields["exdates"]), 2)


# =============================================================================== vCard

class VcardTests(unittest.TestCase):
    def test_v21_quoted_printable_cp1252(self):
        data = ("BEGIN:VCARD\r\nVERSION:2.1\r\nN:Vance;Theodora;;;\r\nFN:Theodora Vance\r\nORG:Calloway\r\n"
                "TEL;CELL;PREF:(513) 555-0188\r\nTEL;WORK;VOICE:(513) 555-0142\r\n"
                "NOTE;CHARSET=WINDOWS-1252;ENCODING=QUOTED-PRINTABLE:Caf=E9 now, don't use. =\r\n=97 R.E.\r\n"
                "REV:20240314T163000Z\r\nEND:VCARD\r\n").encode("cp1252")
        p = R("vcard").read(data, "b.vcf", ctx())
        card = p.blocks[1]
        self.assertEqual(card.fields["note"], "Café now, don't use. — R.E.")
        self.assertEqual(card.fields["tel_cell"], "(513) 555-0188")
        self.assertEqual(card.fields["tel"], ["(513) 555-0188 (cell, pref)", "(513) 555-0142 (work)"])
        self.assertEqual(card.fields["rev"], "2024-03-14T16:30:00Z")
        self.assertEqual(card.locator, "lines 1-11")
        self.assertIn("quoted-printable", card.tags)
        self.assertEqual(rows(p.tables[0])[0]["tel_work"], "(513) 555-0142")

    def test_glued_soft_break_repaired(self):
        data = b"BEGIN:VCARD\r\nVERSION:2.1\r\nNOTE;CHARSET=WINDOWS-1252;ENCODING=QUOTED-PRINTABLE:use. ==97 R.E.\r\nEND:VCARD\r\n"
        p = R("vcard").read(data, "b.vcf", ctx())
        self.assertEqual(p.blocks[1].fields["note"], "use. — R.E.")
        self.assertTrue(any("soft line break" in n for n in p.notes))

    def test_v30_escapes_and_folding(self):
        data = (b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ann Lee\r\nORG:Acme\\, Inc.\r\nEMAIL;TYPE=INTERNET,PREF:ann@ex.\r\n com\r\n"
                b"ADR;TYPE=WORK:;;;Dayton;OH;;USA\r\nEND:VCARD\r\n")
        p = R("vcard").read(data, "o.vcf", ctx())
        f = p.blocks[1].fields
        self.assertEqual(f["org"], "Acme, Inc.")
        self.assertEqual(f["email"], ["ann@ex.com (pref)"])
        self.assertEqual(f["adr"], ["Dayton, OH, USA (work)"])

    def test_real(self):
        p = R("vcard").read(real("contacts/resp_phone_backup_2024-04.vcf"), "x.vcf", ctx())
        tv = [b for b in p.blocks if b.fields.get("tel_cell") == "(513) 555-0188"]
        self.assertEqual(len(tv), 1)                                         # GF23
        self.assertIn("front desk now", tv[0].fields["note"])
        self.assertTrue(tv[0].fields["note"].endswith("— R.E."))


# =============================================================================== WebVTT

def vtt(cues):
    out = ["WEBVTT", ""]
    for i, (a, b, spk, text) in enumerate(cues, 1):
        out += [str(i), f"00:00:{a:02d}.000 --> 00:00:{b:02d}.000", f"<v {spk}>{text}" if spk else text, ""]
    return "\n".join(out).encode()


class VttTests(unittest.TestCase):
    def test_groups_and_speakers(self):
        cues = [(i, i + 1, "Ann" if i < 4 else "Bob", f"line {i}") for i in range(12)]
        p = R("webvtt").read(vtt(cues), "m.vtt", ctx())
        self.assertEqual([b.locator for b in p.blocks],
                         ["cues 1-4 (00:00:00.000-00:00:04.000)", "cues 5-12 (00:00:04.000-00:00:12.000)"])
        self.assertEqual(p.blocks[0].text, "Ann: line 0\nAnn: line 1\nAnn: line 2\nAnn: line 3")
        self.assertEqual(p.blocks[0].fields["speakers"], ["Ann"])
        self.assertEqual(p.blocks[0].fields["speaker"], "Ann")

    def test_alternating_speakers_make_blocks_of_eight(self):
        cues = [(i, i + 1, "Ann" if i % 2 else "Bob", "the air number is up") for i in range(10)]
        p = R("webvtt").read(vtt(cues), "m.vtt", ctx())
        self.assertEqual([b.fields["last_cue"] for b in p.blocks], [8, 10])
        self.assertEqual(p.blocks[0].fields["speakers"], ["Bob", "Ann"])
        self.assertIn("Ann: the air number is up", p.blocks[0].text)       # caption errors kept

    def test_zoom_prefix_and_notes(self):
        data = b"WEBVTT\n\nNOTE exported\n\n1\n00:01.000 --> 00:02.500\nAnn Lee: Hello &amp; welcome\n\n2\n00:03.000 --> 00:04.000\nBob: Hi\n"
        p = R("webvtt").read(data, "z.vtt", ctx())
        self.assertEqual(p.blocks[0].text, "Ann Lee: Hello & welcome\nBob: Hi")
        self.assertEqual(p.blocks[0].locator, "cues 1-2 (00:00:01.000-00:00:04.000)")

    def test_real(self):
        p = R("webvtt").read(real("meetings/2019-11-14_exec-staff.vtt"), "x.vtt", ctx())
        text = "\n".join(b.text for b in p.blocks)
        self.assertIn("Twenty five percent, twelve months, migrate before June thirty.", text)   # GF08


# =============================================================================== draw.io

MODEL = ('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
         '<mxCell id="n1" value="billing-db01&lt;br&gt;MySQL 5.7" vertex="1" parent="1"/>'
         '<mxCell id="n2" value="app &amp;amp; web" vertex="1" parent="1"/>'
         '<mxCell id="e1" value="JDBC" edge="1" parent="1" source="n2" target="n1"/>'
         '<object id="n3" label="NetSuite" owner="fin"><mxCell vertex="1" parent="1"/></object>'
         '</root></mxGraphModel>')


def compress(xml: str) -> str:
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    return base64.b64encode(co.compress(quote(xml, safe="~()*!.'").encode()) + co.flush()).decode()


class DrawioTests(unittest.TestCase):
    def _check(self, p, compressed):
        kinds = [b.kind for b in p.blocks]
        self.assertEqual(kinds, ["diagram", "shape", "shape", "shape", "edge"])
        self.assertEqual(p.blocks[1].text, "billing-db01\nMySQL 5.7")
        self.assertEqual(p.blocks[2].text, "app & web")
        self.assertEqual(p.blocks[3].fields["owner"], "fin")
        self.assertEqual(p.blocks[4].text, "app & web -> billing-db01 MySQL 5.7 [JDBC]")
        self.assertEqual(p.blocks[4].locator, "diagram 1 'Main', cell e1")
        self.assertEqual("decompressed" in p.blocks[0].tags, compressed)

    def test_plain(self):
        data = f'<mxfile><diagram id="d" name="Main">{MODEL}</diagram></mxfile>'.encode()
        self._check(R("drawio").read(data, "a.drawio", ctx()), False)

    def test_compressed(self):
        data = f'<mxfile><diagram id="d" name="Main">{compress(MODEL)}</diagram></mxfile>'.encode()
        p = R("drawio").read(data, "a.drawio", ctx())
        self._check(p, True)
        self.assertTrue(any("compressed" in n for n in p.notes))

    def test_real(self):
        p = R("drawio").read(real("architecture/billing_architecture_2021.drawio"), "x.drawio", ctx())
        self.assertIn("billing-db01\nMySQL 5.7 (primary)\nCobalt Ridge colo, cage 14", [b.text for b in p.blocks])   # GF27


# =============================================================================== hOCR

HOCR = ("<?xml version='1.0' encoding='UTF-8'?>\n<html xmlns='http://www.w3.org/1999/xhtml'><body>"
        "<div class='ocr_page' title='bbox 0 0 100 100; ppageno 0'>"
        "<p class='ocr_par'><span class='ocr_line' title='bbox 0 0 100 10'>"
        "<span class='ocrx_word' title='bbox 0 0 10 10; x_wconf 95'>Notice</span> "
        "<span class='ocrx_word' title='bbox 12 0 20 10; x_wconf 50'>3O</span></span>"
        "<span class='ocr_line' title='bbox 0 20 100 30'><span class='ocrx_word' title='bbox 0 20 10 30; x_wconf 85'>days</span>"
        "</span></p></div></body></html>")


class HocrTests(unittest.TestCase):
    def test_paragraph_lines_conf(self):
        p = R("hocr").read(HOCR.encode(), "a.hocr", ctx())
        b = p.blocks[0]
        self.assertEqual(b.text, "Notice 3O\ndays")
        self.assertEqual(b.locator, "page 1, paragraph 1")
        self.assertEqual(b.fields["mean_conf"], 76.7)
        self.assertEqual(b.fields["low_conf_words"], [{"word": "3O", "conf": 50}])
        self.assertIn("low-confidence", b.tags)

    def test_words_only_grouped_by_row(self):
        h = ("<html><body><div class='ocr_page' id='page_1'>"
             "<span class='ocrx_word' title='bbox 50 0 60 10; x_wconf 90'>b</span>"
             "<span class='ocrx_word' title='bbox 0 0 10 10; x_wconf 90'>a</span>"
             "<span class='ocrx_word' title='bbox 0 30 10 40; x_wconf 90'>c</span></div></body></html>")
        p = R("hocr").read(h.encode(), "a.hocr", ctx())
        self.assertEqual(p.blocks[0].text, "a b\nc")
        self.assertEqual(p.blocks[0].locator, "page 1")
        self.assertEqual(p.blocks[0].fields["low_conf_words"], [])

    def test_real(self):
        rel = "scans/contract_amendments/Amendment_No3_001g80BHrmdaGdFXLh_2019.hocr"
        p = R("hocr").read(real(rel), rel, ctx())
        low = [w["word"] for w in p.blocks[0].fields["low_conf_words"]]
        self.assertIn("$2SO,OOO.OO.", low)                                   # GF45: digits read as letters


if __name__ == "__main__":
    unittest.main()
