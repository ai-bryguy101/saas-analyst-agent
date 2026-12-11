"""Readers for the "legacy" family: mainframe records and print reports,
dBase, Lotus 1-2-3, Excel 97 (.xls), QuickBooks IIF and MySQL dumps.

Run from the repo root:
    PYTHONPATH=backend python3 -m unittest tests.test_readers_legacy -v
Samples are built as bytes here; one test per reader also reads its real file
in data/raw and checks a known value."""
from __future__ import annotations

import struct
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from harness.parse.engine import make_context, parse_bytes
from harness.parse.readers.base import ReadContext

ROOT = Path(__file__).resolve().parents[2]
RAW = "data/raw"


def real(rel: str):
    """Parse a real file through the engine: (parsed, sniffed type, reader name)."""
    p, kind, name, _v = parse_bytes((ROOT / rel).read_bytes(), rel, make_context(ROOT))
    return p, kind, name


def rows_of(table) -> list[dict]:
    return [dict(zip(table.columns, r)) for r in table.rows]


def table(parsed, name):
    return next(t for t in parsed.tables if t.name == name)


# ============================================================== mainframe

CPY_SMALL = """      *  TEST RECORD  LRECL=40
      *  DATES ARE CYYMMDD
       01  TST-REC.
           05  TST-TYPE                PIC X(1).
               88  TST-IS-DETAIL               VALUE 'D'.
               88  TST-IS-TRAILER              VALUE 'T'.
           05  TST-CUST                PIC 9(6).
           05  TST-DATE                PIC 9(7).
           05  TST-NAME                PIC X(10).
           05  TST-AMT                 PIC S9(7)V99 COMP-3.
      *        AMOUNT IN DOLLARS
           05  TST-BAL                 PIC S9(5)V99.
           05  FILLER                  PIC X(4).
      *  TRAILER: TST-CUST=RECORD COUNT, TST-AMT=SUM OF TST-AMT
"""
# lengths: 1 + 6 + 7 + 10 + 5 + 7 + 4 = 40


def packed(cents: int, nbytes: int) -> bytes:
    s = str(abs(cents)).rjust(nbytes * 2 - 1, "0")
    nib = [int(c) for c in s] + [0xD if cents < 0 else 0xC]
    return bytes((nib[i] << 4) | nib[i + 1] for i in range(0, len(nib), 2))


def ebc_rec(typ, cust, dt, name, amt_cents, bal_zoned_ebc: bytes) -> bytes:
    return (typ.encode("cp037") + cust.encode("cp037") + dt.encode("cp037") + name.ljust(10).encode("cp037")
            + packed(amt_cents, 5) + bal_zoned_ebc + b"\x00" * 4)


class MainframeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "TSTREC.CPY").write_text(CPY_SMALL)
        self.ctx = ReadContext(root=self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def reader(self):
        from harness.parse.readers.mainframe import MainframeRecordsReader
        return MainframeRecordsReader()

    def test_copybook_layout(self):
        from harness.parse.readers.mainframe import parse_copybook
        cb = parse_copybook(CPY_SMALL)
        self.assertEqual(cb.name, "TST-REC")
        self.assertEqual(cb.length, 40)
        got = [(f.name, f.offset, f.length, f.kind, f.scale, f.signed) for f in cb.fields]
        self.assertEqual(got, [("TST-TYPE", 0, 1, "X", 0, False), ("TST-CUST", 1, 6, "9", 0, False),
                               ("TST-DATE", 7, 7, "9", 0, False), ("TST-NAME", 14, 10, "X", 0, False),
                               ("TST-AMT", 24, 5, "P", 2, True), ("TST-BAL", 29, 7, "9", 2, True),
                               ("FILLER", 36, 4, "X", 0, False)])
        self.assertEqual(cb.fields[0].conditions, [("TST-IS-DETAIL", ["D"]), ("TST-IS-TRAILER", ["T"])])
        self.assertEqual(cb.fields[4].comments, ["AMOUNT IN DOLLARS"])

    def test_decoders(self):
        from harness.parse.readers.mainframe import cyymmdd, unpack_comp3, unzone
        self.assertEqual(unpack_comp3(bytes.fromhex("000179033C"), 2), 1790.33)
        self.assertEqual(unpack_comp3(bytes.fromhex("000000125D"), 2), -1.25)
        self.assertEqual(unzone(b"0001234{", False, 2), 123.40)
        self.assertEqual(unzone(b"0001234}", False, 2), -123.40)
        self.assertEqual(unzone(b"0000012J", False, 2), -1.21)
        self.assertEqual(unzone(b"0000012A", False, 0), 121)
        self.assertEqual(unzone("000012".encode("cp037") + b"\xd5", True, 2), -1.25)
        self.assertEqual(cyymmdd("0991104"), ("1999-11-04", []))
        self.assertEqual(cyymmdd("1000114"), ("2000-01-14", []))
        self.assertEqual(cyymmdd("0000114"), ("2000-01-14", ["y2k-date"]))
        self.assertEqual(cyymmdd("0000000"), (None, []))

    def test_ebcdic_records(self):
        recs = (ebc_rec("D", "001207", "0991231", "ACME", 179033, b"\xf0\xf0\xf0\xf0\xf1\xf2\xc5")
                + ebc_rec("D", "001208", "0000114", "BETA", -2500, b"\xf0\xf0\xf0\xf0\xf0\xf0\xd0")
                + ebc_rec("T", "000002", "0991231", "TRAILER", 176533, b"\xf0" * 6 + b"\xc0"))
        p = self.reader().read(recs, "TSTREC.Y1999", self.ctx)
        t = p.tables[0]
        self.assertEqual(t.name, "TST-REC")
        self.assertEqual(t.columns, ["TST-TYPE", "TST-TYPE-88", "TST-CUST", "TST-DATE", "TST-DATE-RAW", "TST-NAME",
                                     "TST-AMT", "TST-BAL", "TST-BAL-RAW", "_flags"])
        self.assertEqual(t.rows, [
            ["D", "TST-IS-DETAIL", "001207", "1999-12-31", "0991231", "ACME", 1790.33, 1.25, "000012E", None],
            ["D", "TST-IS-DETAIL", "001208", "2000-01-14", "0000114", "BETA", -25.0, 0.0, "000000}",
             "y2k-date:TST-DATE"]])
        self.assertEqual(t.lines, ["record 1", "record 2"])
        self.assertIn("trailer record 3 left out of the table", p.notes)
        summary = p.blocks[0]
        self.assertEqual(summary.kind, "table_summary")
        self.assertIn("trailer TST-CUST=000002 vs 2 records: OK", summary.text)
        self.assertIn("trailer TST-AMT=1765.33 vs sum of TST-AMT 1765.33: OK", summary.text)

    def test_ascii_overpunch_and_claim(self):
        def line(typ, cust, dt, name, bal):
            return typ + cust + dt + name.ljust(10) + "?????" + bal + "    "
        # COMP-3 bytes cannot live in an ASCII line, so this copybook has none
        cpy = CPY_SMALL.replace("PIC S9(7)V99 COMP-3.", "PIC X(5).")
        (self.root / "TSTREC.CPY").write_text(cpy)
        text = "\r\n".join([line("D", "004417", "1040802", "RIVERBEND", "0001234{"[1:]),
                            line("X", "002318", "1010917", "CALLOWAY", "0000980}"[1:])]) + "\r\n"
        data = text.encode("ascii")
        r = self.reader()
        self.assertTrue(r.claims("TSTREC.TXT", data, "text", self.ctx))
        self.assertFalse(r.claims("TSTREC.TXT", data + b"short line\r\n", "text", self.ctx))
        p = r.read(data, "TSTREC.TXT", self.ctx)
        rows = rows_of(p.tables[0])
        self.assertEqual([(x["TST-TYPE"], x["TST-TYPE-88"], x["TST-CUST"], x["TST-BAL"], x["TST-BAL-RAW"], x["_flags"])
                          for x in rows],
                         [("D", "TST-IS-DETAIL", "004417", 123.4, "001234{", None),
                          ("X", None, "002318", -98.0, "000980}", "not-in-88:TST-TYPE=X")])
        self.assertEqual(p.tables[0].lines, ["line 1", "line 2"])
        self.assertIn("1 rows flagged not-in-88:TST-TYPE=X", p.notes)
        self.assertIn("TST-TYPE value 'X' is not in the copybook's 88-levels (1 rows)", p.blocks[0].text)

    def test_real_brix_invoices_1999(self):
        p, kind, name = real(f"{RAW}/brix_mainframe/BRXINV.Y1999")
        self.assertEqual((kind, name), ("ebcdic", "mainframe_records"))
        rows = [r for r in rows_of(p.tables[0]) if r["INV-CUST-NO"] == "001207"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(round(sum(r["INV-AMT"] for r in rows), 2), 7161.32)
        self.assertIn("trailer INV-AMT=2620226.23 vs sum of INV-AMT 2620226.23: OK", p.blocks[0].text)

    def test_real_brix_y2k_and_customers(self):
        p, _k, _n = real(f"{RAW}/brix_mainframe/BRXINV.Y2000")
        y2k = [r for r in rows_of(p.tables[0]) if r["_flags"] and "y2k-date:INV-DATE" in r["_flags"]]
        self.assertTrue(y2k)
        self.assertTrue(all(r["INV-DATE"].startswith("2000-01") and r["INV-DATE-RAW"].startswith("000") for r in y2k))
        p, kind, name = real(f"{RAW}/brix_mainframe/BRXCUST.TXT")
        self.assertEqual((kind, name), ("text", "mainframe_records"))
        by_no = {r["CUST-NO"]: r for r in rows_of(p.tables[0])}
        self.assertEqual(by_no["004417"]["CUST-NAME"], "RIVERBEND UNIFIED SCHOOLS")
        self.assertEqual(by_no["002318"]["CUST-STATUS"], "X")
        self.assertEqual(by_no["002318"]["_flags"], "not-in-88:CUST-STATUS=X")
        self.assertIn("CUST-STATUS value 'X' is not in the copybook's 88-levels", p.blocks[0].text)


# ============================================================== print report

def _report(pages_body: list[list[str]]) -> bytes:
    hdr = ["RPT001                              ACME CORP                                   PAGE {n}",
           "                   AGED AR AS OF 12/31/2009", "",
           f"{'CUST NO':<8} {'CUSTOMER NAME':<30} {'INVOICE':<8} {'DAYS':>5} {'CURRENT':>14} {'OVER 90':>14}",
           "-" * 100]
    pages = ["\r\n".join([h.replace("{n}", str(i + 1)) for h in hdr] + body) for i, body in enumerate(pages_body)]
    return ("\x0c" + "\r\n\x0c".join(pages) + "\r\n").encode("ascii")


def _det(cno, name, inv, days, cur, o90):
    return f"{cno:<8} {name:<30} {inv:<8} {days:>5} {cur:>14} {o90:>14}"


class PrintReportTests(unittest.TestCase):
    def test_pages_detail_and_totals(self):
        from harness.parse.readers.mainframe import PrintReportReader
        data = _report([
            [_det("000001", "A FULL THIRTY CHARACTER NAME!!", "0000001", "10", "100.00", ""),
             _det("000001", "A FULL THIRTY CHARACTER NAME!!", "0000002", "95", "", "1,200.50"),
             f"{'':<8} {'** CUSTOMER TOTAL':<30} {'':<8} {'':>5} {'100.00':>14} {'1,200.50':>14}", ""],
            [_det("000002", "BETA LLC", "0000003", "120", "", "50.00"),
             f"{'':<8} {'** CUSTOMER TOTAL':<30} {'':<8} {'':>5} {'0.00':>14} {'50.00':>14}",
             "=" * 100,
             f"{'':<8} {'*** REPORT TOTAL':<30} {'':<8} {'':>5} {'100.00':>14} {'1,250.50':>14}",
             "END OF REPORT"]])
        r = PrintReportReader()
        ctx = ReadContext(root=ROOT)
        self.assertTrue(r.claims("X.PRN", data, "text", ctx))
        self.assertFalse(r.claims("X.txt", b"page one\x0cpage two\n", "text", ctx))
        p = r.read(data, "X.PRN", ctx)
        self.assertEqual([b.locator for b in p.blocks if b.kind == "page"], ["page 1", "page 2"])
        det = table(p, "detail")
        self.assertEqual(det.columns, ["CUST NO", "CUSTOMER NAME", "INVOICE", "DAYS", "CURRENT", "OVER 90"])
        self.assertEqual(det.rows, [["000001", "A FULL THIRTY CHARACTER NAME!!", "0000001", "10", "100.00", None],
                                    ["000001", "A FULL THIRTY CHARACTER NAME!!", "0000002", "95", None, "1,200.50"],
                                    ["000002", "BETA LLC", "0000003", "120", None, "50.00"]])
        self.assertEqual(det.lines, ["page 1 line 6", "page 1 line 7", "page 2 line 15"])
        tot = table(p, "totals")
        self.assertEqual(tot.columns, ["label", "for CUST NO", "CURRENT", "OVER 90"])
        self.assertEqual(tot.rows, [["** CUSTOMER TOTAL", "000001", "100.00", "1,200.50"],
                                    ["** CUSTOMER TOTAL", "000002", "0.00", "50.00"],
                                    ["*** REPORT TOTAL", None, "100.00", "1,250.50"]])
        self.assertIn("*** REPORT TOTAL (page 2 line 18): CURRENT=100.00, OVER 90=1,250.50", p.blocks[0].text)

    def test_real_aged_ar(self):
        p, kind, name = real(f"{RAW}/brix_mainframe/reports/AGEDAR_091231.PRN")
        self.assertEqual(name, "mainframe_print_report")
        tot = rows_of(table(p, "totals"))
        rep = next(r for r in tot if r["label"] == "*** REPORT TOTAL")
        self.assertEqual(rep["OVER 90"], "104,536.14")
        det = table(p, "detail")
        o90 = sum(Decimal(r["OVER 90"].replace(",", "")) for r in rows_of(det) if r["OVER 90"])
        self.assertEqual(o90, Decimal("104536.14"))
        self.assertEqual(len([b for b in p.blocks if b.kind == "page"]), 3)


# ============================================================== dBase

def make_dbf(fields, rows, deleted) -> bytes:
    rec_len = 1 + sum(f[2] for f in fields)
    hlen = 32 + 32 * len(fields) + 1
    out = bytearray(struct.pack("<BBBBIHH20x", 0x03, 103, 11, 21, len(rows), hlen, rec_len))
    for name, typ, ln, dec in fields:
        out += struct.pack("<11sc4xBB14x", name.encode(), typ.encode(), ln, dec)
    out += b"\x0d"
    for row, d in zip(rows, deleted):
        out += b"*" if d else b" "
        for (name, typ, ln, dec), v in zip(fields, row):
            s = v.rjust(ln) if typ == "N" else v.ljust(ln)
            out += s.encode("cp437")[:ln]
    return bytes(out + b"\x1a")


class DbaseTests(unittest.TestCase):
    FIELDS = [("CUSTNO", "C", 6, 0), ("NAME", "C", 12, 0), ("LASTCALL", "D", 8, 0),
              ("POT", "N", 10, 2), ("ACTIVE", "L", 1, 0)]

    def read(self, data):
        from harness.parse.readers.dbase import DbaseReader
        return DbaseReader().read(data, "sales/CONTACTS.DBF", ReadContext(root=ROOT))

    def test_rows_and_deleted(self):
        data = make_dbf(self.FIELDS, [["002318", "CALLOWAY", "20031006", "120000.00", "T"],
                                      ["004141", "UNION Ç", "        ", "", "?"],
                                      ["", "GONE", "19990101", "12.5", "F"]], [False, True, False])
        p = self.read(data)
        t = p.tables[0]
        self.assertEqual(t.name, "CONTACTS")
        self.assertEqual(t.columns, ["CUSTNO", "NAME", "LASTCALL", "POT", "ACTIVE", "_deleted", "_flags"])
        self.assertEqual(t.rows, [["002318", "CALLOWAY", "2003-10-06", 120000.0, True, False, None],
                                  ["004141", "UNION Ç", None, None, None, True, "deleted,logical-unknown:ACTIVE"],
                                  ["", "GONE", "1999-01-01", 12.5, False, False, None]])
        self.assertEqual(t.lines, ["record 1", "record 2", "record 3"])
        self.assertIn("1 rows flagged deleted ('*') kept with _deleted = true", p.notes)
        self.assertIn("deleted-rows-kept", t.tags)
        self.assertIn("last updated 2003-11-21, 3 records (1 marked deleted but kept)", p.blocks[0].text)

    def test_bad_header(self):
        from harness.parse.model import ReadError
        data = bytearray(make_dbf(self.FIELDS, [["1", "A", "20000101", "1", "T"]], [False]))
        data[10] = 99           # record length no longer matches the fields
        with self.assertRaises(ReadError):
            self.read(bytes(data))

    def test_real_contacts(self):
        p, kind, name = real(f"{RAW}/sales_dbase_2003/CONTACTS.DBF")
        self.assertEqual((kind, name), ("dbf", "dbase"))
        rows = rows_of(p.tables[0])
        cal = rows[-1]
        self.assertEqual((cal["CUSTNO"], cal["CONTACT"], cal["POTENTIAL"], cal["LASTCALL"]),
                         ("002318", "THEODORA VANCE", 120000.0, "2003-10-06"))
        self.assertEqual(sum(r["_deleted"] for r in rows), 28)


# ============================================================== Lotus

def make_wk1(cells, formulas=()) -> bytes:
    out = struct.pack("<HHH", 0x0000, 2, 0x0406)
    out += struct.pack("<HH4H", 0x0006, 8, 0, 0, 5, 9)
    for (col, row), v in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if isinstance(v, str):
            d = struct.pack("<BHH", 0xFF, col, row) + v.encode("cp437") + b"\x00"
            out += struct.pack("<HH", 0x000F, len(d)) + d
        elif isinstance(v, int):
            out += struct.pack("<HHBHHh", 0x000D, 7, 0xFF, col, row, v)
        else:
            out += struct.pack("<HHBHHd", 0x000E, 13, 0x82, col, row, v)
    for (col, row), val, code in formulas:
        d = struct.pack("<BHHdH", 0xFF, col, row, val, len(code)) + code
        out += struct.pack("<HH", 0x0010, len(d)) + d
    return out + struct.pack("<HH", 0x0001, 0)


class LotusTests(unittest.TestCase):
    def read(self, data):
        from harness.parse.readers.lotus import LotusReader
        return LotusReader().read(data, "fin/BUDGET.WK1", ReadContext(root=ROOT))

    def test_grid_and_text(self):
        cells = {(0, 0): "'BUDGET (DRAFT 1)", (0, 2): "'DEPT", (1, 2): '"Q1', (2, 2): '"TOTAL',
                 (0, 3): "'MARKETING", (1, 3): 18700.0, (0, 4): "^G&A", (1, 4): 250}
        p = self.read(make_wk1(cells, formulas=[((2, 3), 18700.0, b"\x01\x00\x80\x00\x80\x03")]))
        t = p.tables[0]
        self.assertEqual(t.columns, ["A", "B", "C"])
        self.assertEqual(t.rows, [["BUDGET (DRAFT 1)", None, None], ["DEPT", "Q1", "TOTAL"],
                                  ["MARKETING", 18700, 18700], ["G&A", 250, None]])
        self.assertEqual(t.lines, ["row 1", "row 3", "row 4", "row 5"])
        sheet = next(b for b in p.blocks if b.kind == "sheet")
        self.assertEqual(sheet.text.splitlines(), [
            "row 1: BUDGET (DRAFT 1)", "row 3: DEPT | Q1 | TOTAL",
            "row 4: MARKETING — Q1: 18,700 | TOTAL: 18,700 (formula)", "row 5: G&A — Q1: 250"])
        self.assertEqual(sheet.tags, ["draft"])
        self.assertEqual(sheet.fields["formulas"], {"C4": "010080008003"})

    def test_not_lotus(self):
        from harness.parse.model import ReadError
        with self.assertRaises(ReadError):
            self.read(b"\x09\x00\x04\x00hello")

    def test_real_budgets(self):
        p, kind, name = real(f"{RAW}/finance_lotus_1997/BUDG97R.WK1")
        self.assertEqual((kind, name), ("wk1", "lotus_wk1"))
        mk = next(r for r in p.tables[0].rows if r[0] == "MARKETING")
        self.assertEqual(mk[5], 73600)
        self.assertIn("approved", p.blocks[0].tags)
        self.assertIn("MARKETING — Q1: 18,700", p.blocks[1].text)
        p, _k, _n = real(f"{RAW}/finance_lotus_1997/BUDGET97.WK1")
        self.assertEqual(next(r for r in p.tables[0].rows if r[0] == "MARKETING")[5], 92100)
        self.assertIn("draft", p.blocks[0].tags)


# ============================================================== xls

class XlsTests(unittest.TestCase):
    def test_formula_tokens(self):
        from harness.parse.readers.xls import decode_rgce
        # C4+IF(ISNUMBER(D4),D4,0), as xlwt writes it (with tAttr jumps)
        rgce = bytes.fromhex("44030002c044030003c04180001902090044030003c019080a001e0000190803002203010003")
        self.assertEqual(decode_rgce(rgce), "=C4+IF(ISNUMBER(D4),D4,0)")
        self.assertEqual(decode_rgce(bytes.fromhex("2503000c0004c004c019100000")), "=SUM(E4:E13)")
        self.assertEqual(decode_rgce(bytes.fromhex("1e0200" "1f000000000000f83f" "05")), "=2*1.5")

    def test_hidden_sheet_from_patched_bytes(self):
        """Flip the second sheet of a real workbook to hidden in its BOUNDSHEET record."""
        from harness.parse.readers.xls import XlsReader
        data = bytearray((ROOT / RAW / "spreadsheets/BRIX_status_codes_2012.xls").read_bytes())
        k = data.find(b"\x05\x00notes")              # BOUNDSHEET name: length 5, 8-bit chars
        self.assertGreater(k, 0)
        data[k - 2] = 1                                # visibility byte: 1 = hidden
        p = XlsReader().read(bytes(data), "x.xls", ReadContext(root=ROOT))
        notes = table(p, "notes")
        self.assertEqual(notes.tags, ["hidden-sheet"])
        self.assertIn("sheet notes is hidden", p.notes)
        self.assertEqual(table(p, "codes").tags, [])

    def test_real_status_codes(self):
        p, kind, name = real(f"{RAW}/spreadsheets/BRIX_status_codes_2012.xls")
        self.assertEqual((kind, name), ("xls", "xls_biff"))
        codes = table(p, "codes")
        self.assertEqual(codes.columns, ["Code", "Meaning", "In copybook?", "Notes"])
        self.assertEqual(codes.rows[3], ["X", "Migrated to Ledger (cloud) - BRIX record frozen", "N",
                                         "Added 7/2011 by hand, never added to BRXCUST.CPY"])
        self.assertEqual(codes.lines[3], "row 7")
        block = next(b for b in p.blocks if b.locator == "sheet codes")
        self.assertIn("Code: X | Meaning: Migrated to Ledger (cloud)", block.text)
        self.assertTrue(any("merged cells A1:D1" in n for n in p.notes))

    def test_real_commissions_formulas(self):
        p, _k, _n = real(f"{RAW}/spreadsheets/Commissions_FY2009_final_REVISED_bk.xls")
        t = p.tables[0]
        first = dict(zip(t.columns, t.rows[0]))
        self.assertEqual((first["First"], first["License"], first["Total"], first["Rate"]),
                         ("Bryce", 149300, None, "8%"))
        self.assertEqual(first["_formulas"], "E4=C4+IF(ISNUMBER(D4),D4,0) (no cached value)")
        self.assertIn("formula-no-cached-value", t.tags)


# ============================================================== IIF

IIF_SAMPLE = "\r\n".join([
    "!ACCNT\tNAME\tACCNTTYPE", "ACCNT\tSubscription Revenue\tINC",
    "!TRNS\tTRNSID\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tDOCNUM\tMEMO",
    "!SPL\tSPLID\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tDOCNUM\tMEMO",
    "!ENDTRNS",
    "TRNS\t\tINVOICE\t1/3/13\tAccounts Receivable\tHill Builders\t351.00\t00012\t",
    "SPL\t\tINVOICE\t1/3/13\tSubscription Revenue\tHill Builders\t-243.00\t00012\tSeats",
    "SPL\t\tINVOICE\t1/3/13\tSubscription Revenue\tHill Builders\t-108.00\t00012\tAdd-on",
    "ENDTRNS",
    "TRNS\t\tPAYMENT\t12/31/12\tUndeposited Funds\tHill Builders\t351.00\t\tACH",
    "SPL\t\tPAYMENT\t12/31/12\tAccounts Receivable\tHill Builders\t-350.00\t\t",
    "ENDTRNS"]) + "\r\n"


class IifTests(unittest.TestCase):
    def read(self, text):
        from harness.parse.readers.iif import IifReader
        return IifReader().read(text.encode("cp1252"), "qb/x.IIF", ReadContext(root=ROOT))

    def test_tables_and_links(self):
        p = self.read(IIF_SAMPLE)
        trns, spl, acc = table(p, "TRNS"), table(p, "SPL"), table(p, "ACCNT")
        self.assertEqual(trns.columns, ["_trns_no", "TRNSID", "TRNSTYPE", "DATE", "ACCNT", "NAME", "AMOUNT",
                                        "DOCNUM", "MEMO", "DATE_ISO"])
        self.assertEqual(trns.rows, [[1, "", "INVOICE", "1/3/13", "Accounts Receivable", "Hill Builders", "351.00",
                                      "00012", "", "2013-01-03"],
                                     [2, "", "PAYMENT", "12/31/12", "Undeposited Funds", "Hill Builders", "351.00",
                                      "", "ACH", "2012-12-31"]])
        self.assertEqual(trns.lines, ["line 6", "line 10"])
        self.assertEqual([r[0] for r in spl.rows], [1, 1, 2])
        self.assertEqual([r[6] for r in spl.rows], ["-243.00", "-108.00", "-350.00"])
        self.assertEqual(acc.rows, [["Subscription Revenue", "INC"]])

    def test_transaction_blocks(self):
        p = self.read(IIF_SAMPLE)
        recs = [b for b in p.blocks if b.kind == "record"]
        self.assertEqual([b.locator for b in recs], ["lines 6-9", "lines 10-12"])
        self.assertEqual(recs[0].text.splitlines()[0], "Transaction 1: INVOICE 1/3/13 (2013-01-03) Hill Builders doc 00012")
        self.assertEqual(recs[0].tags, [])
        self.assertEqual(recs[1].tags, ["unbalanced"])           # 351.00 - 350.00
        self.assertEqual(recs[0].fields["trns"]["DATE_ISO"], "2013-01-03")
        self.assertIn("1 transactions whose TRNS and SPL amounts do not sum to zero", p.notes)

    def test_real_iif_revenue_2013(self):
        p, kind, name = real(f"{RAW}/billing_tallyflow_2012-2014/quickbooks/TallyFlow_QB_2012-2014.IIF")
        self.assertEqual((kind, name), ("iif", "quickbooks_iif"))
        trns = {r["_trns_no"]: r for r in rows_of(table(p, "TRNS"))}
        rev = Decimal(0)
        for s in rows_of(table(p, "SPL")):
            t = trns[s["_trns_no"]]
            if s["ACCNT"] == "Subscription Revenue" and t["DATE_ISO"].startswith("2013") \
                    and t["TRNSTYPE"] in ("INVOICE", "CREDIT MEMO"):
                rev -= Decimal(s["AMOUNT"])
        self.assertEqual(rev, Decimal("1193998.60"))


# ============================================================== MySQL dump

DUMP = ("-- MySQL dump 10.13\n--\n-- Host: db01    Database: ledger\n\n"
        "/*!40101 SET NAMES latin1 */;\n\n"
        "CREATE TABLE `customers` (\n  `id` int(11) NOT NULL,\n  `name` varchar(120) NOT NULL,\n"
        "  `seat_price` decimal(8,2) DEFAULT NULL COMMENT 'net of discount',\n"
        "  `created_at` datetime NOT NULL DEFAULT '0000-00-00 00:00:00',\n  PRIMARY KEY (`id`)\n"
        ") ENGINE=MyISAM DEFAULT CHARSET=latin1;\n\n"
        "INSERT INTO `customers` VALUES (1,'O\\'Brien, (Ltd)',27.9,'2013-07-01 09:46:00'),"
        "(2,'CafÃ© Rouge',NULL,'0000-00-00 00:00:00'),(3,'St. Brigidâ??s',-1.5e2,'2012-01-01 00:00:00');\n"
        "-- Dump completed\n")


class MysqlDumpTests(unittest.TestCase):
    def read(self, text):
        from harness.parse.readers.sqldump import MysqlDumpReader
        return MysqlDumpReader().read(text.encode("cp1252"), "x/dump.sql", ReadContext(root=ROOT))

    def test_rows_escapes_and_quirks(self):
        p = self.read(DUMP)
        t = p.tables[0]
        self.assertEqual(t.columns, ["id", "name", "seat_price", "created_at", "_flags", "_raw"])
        self.assertEqual(t.rows, [
            ["1", "O'Brien, (Ltd)", "27.9", "2013-07-01 09:46:00", None, None],
            ["2", "Café Rouge", None, "0000-00-00 00:00:00", "mojibake-repaired:name,zero-date:created_at",
             '{"name": "CafÃ© Rouge"}'],
            ["3", "St. Brigid’s", "-1.5e2", "2012-01-01 00:00:00", "mojibake-lossy-repair:name",
             '{"name": "St. Brigidâ??s"}']])
        self.assertEqual(t.lines, ["line 15", "line 15", "line 15"])
        self.assertEqual(sorted(t.tags), ["mojibake-repaired", "zero-date"])
        self.assertIn("`customers`: 1 zero dates in created_at", p.notes)
        summ = next(b for b in p.blocks if b.kind == "table_summary")
        self.assertIn("seat_price decimal(8,2) ('net of discount')", summ.text)
        comments = [b for b in p.blocks if b.kind == "comment"]
        self.assertEqual([(b.locator, b.text.splitlines()[0]) for b in comments],
                         [("lines 1-3", "MySQL dump 10.13"), ("line 16", "Dump completed")])

    def test_values_parser(self):
        from harness.parse.readers.sqldump import parse_values
        self.assertEqual(parse_values("(1,'a\\\\b\\n',NULL,''),(2,'x''y',0x1F,'',3);"),
                         [["1", "a\\b\n", None, ""], ["2", "x'y", "0x1F", "", "3"]])

    def test_real_ledger_calloway(self):
        p, kind, name = real(f"{RAW}/billing_ledger_mysql_2011-2017/ledger_dump_2017-03-31.sql")
        self.assertEqual((kind, name), ("sql_dump", "mysql_dump"))
        cust = rows_of(table(p, "customers"))
        cal = next(r for r in cust if r["brix_no"] == "002318")
        self.assertEqual((cal["name"], cal["seat_price"], cal["discount_pct"]),
                         ("Calloway Facilities Management, Inc.", "27.9", "0.00"))
        self.assertEqual(table(p, "customers").lines[0], "line 27")
        self.assertGreater(len(table(p, "invoices").rows), 40000)


if __name__ == "__main__":
    unittest.main()
