"""Readers for the "office" family: PDF, Word (.docx), PowerPoint (.pptx),
Excel (.xlsx) and RTF.

Run from the repo root:
    PYTHONPATH=backend python3 -m unittest tests.test_readers_office -v
Samples are built as bytes here (hand-written PDF and PPTX/RTF, python-docx
and openpyxl for DOCX/XLSX); one test per reader also reads a real file in
data/raw and checks a known value (skipped when data/raw is missing)."""
from __future__ import annotations

import io
import re
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path

from harness.parse.engine import make_context, parse_bytes
from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import ReadContext
from harness.parse.sniff import sniff

ROOT = Path(__file__).resolve().parents[2]
RAW = "data/raw"
HAVE_RAW = (ROOT / RAW).is_dir()


def real(rel: str):
    p, kind, name, _v = parse_bytes((ROOT / rel).read_bytes(), rel, make_context(ROOT))
    return p, kind, name


def all_text(p: Parsed) -> str:
    parts = [b.text for b in p.blocks]
    for t in p.tables:
        for r in t.rows:
            parts.append("; ".join(f"{c}: {'' if v is None else v}" for c, v in zip(t.columns, r)))
    return re.sub(r"\s+", " ", "\n".join(parts)).lower()


def kinds(p: Parsed) -> list[str]:
    return [b.kind for b in p.blocks]


def block(p: Parsed, kind: str, n: int = 0) -> Block:
    return [b for b in p.blocks if b.kind == kind][n]


# ============================================================== PDF

def make_pdf(pages: list[dict], acro: list[tuple[str, str]] | None = None) -> bytes:
    """A minimal PDF. Each page: {"lines": [(x, y, text)], "rotate": 0}.
    acro: AcroForm text fields (name, value) placed on page 1."""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objs) + 1 + 0
    objs.append(b"")                       # placeholder for /Pages
    page_ids = []
    field_ids = []
    for pi, pg in enumerate(pages):
        ops = []
        for x, y, text in pg["lines"]:
            esc = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"BT /F1 11 Tf {x} {y} Td ({esc}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        annots = b""
        if acro and pi == 0:
            for k, (name, value) in enumerate(acro):
                fid = add(("<< /Type /Annot /Subtype /Widget /FT /Tx /T (%s) /V (%s) /Rect [200 %d 400 %d] "
                           "/P %d 0 R >>" % (name, value, 600 - 30 * k, 620 - 30 * k, len(objs) + len(acro) - k + 1)
                           ).encode("latin-1"))
                field_ids.append(fid)
            annots = b" /Annots [" + b" ".join(b"%d 0 R" % f for f in field_ids) + b"]"
        rot = b" /Rotate %d" % pg["rotate"] if pg.get("rotate") else b""
        pid = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                  b"/Resources << /Font << /F1 %d 0 R >> >>%s%s >>" % (pages_id, content, font, rot, annots))
        page_ids.append(pid)
    objs[pages_id - 1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % p for p in page_ids) + \
        b"] /Count %d >>" % len(page_ids)
    acro_ref = b""
    if field_ids:
        acro_ref = b" /AcroForm << /Fields [" + b" ".join(b"%d 0 R" % f for f in field_ids) + b"] >>"
    cat = add(b"<< /Type /Catalog /Pages %d 0 R%s >>" % (pages_id, acro_ref))
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, body in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, cat, x)
    return bytes(out)


class FakeImages:
    def __init__(self):
        self.calls = []

    def read_page(self, image_bytes, path, page, total):
        self.calls.append((image_bytes[:8], path, page, total))
        return Parsed(blocks=[Block("image_text", f"SCANNED TEXT {page}/{total}", f"page {page}", tags=["machine-read"])],
                      cost_usd=0.01)


class PdfTests(unittest.TestCase):
    def read(self, data, images=None, path="x/doc.pdf"):
        from harness.parse.readers.pdf import PdfReader
        return PdfReader().read(data, path, ReadContext(root=ROOT, images=images))

    def test_pages_text(self):
        data = make_pdf([{"lines": [(72, 720, "INVOICE"), (72, 700, "Number: CRC-1"), (72, 680, "TOTAL USD 7,258.96")]},
                         {"lines": [(72, 720, "Page two (continued)")]}])
        self.assertEqual(sniff(data), "pdf")
        p = self.read(data)
        self.assertEqual(kinds(p), ["page", "page"])
        self.assertEqual(p.blocks[0].text, "INVOICE\nNumber: CRC-1\nTOTAL USD 7,258.96")
        self.assertEqual(p.blocks[0].locator, "page 1")
        self.assertEqual(p.blocks[1].text, "Page two (continued)")
        self.assertEqual(p.blocks[1].locator, "page 2")

    def test_rotated_page_reads_in_order(self):
        data = make_pdf([{"lines": [(54, 730, "CREDIT MEMO"), (54, 700, "Number: CM-2021-0917"),
                                    (54, 670, "TOTAL USD -1,850.00")], "rotate": 90}])
        p = self.read(data)
        b = p.blocks[0]
        self.assertEqual(b.text, "CREDIT MEMO\nNumber: CM-2021-0917\nTOTAL USD -1,850.00")
        self.assertIn("rotated-page", b.tags)
        self.assertEqual(b.fields["rotation"], 90)
        self.assertTrue(any("sideways" in n for n in p.notes))

    def test_acroform_fields(self):
        data = make_pdf([{"lines": [(54, 740, "Vendor Setup Form")]}],
                        acro=[("vendor_name", "Cobalt Ridge LLC"), ("terms", "Net 30")])
        p = self.read(data)
        ff = block(p, "form_field")
        self.assertEqual(ff.text, "vendor_name: Cobalt Ridge LLC\nterms: Net 30")
        self.assertEqual(ff.fields, {"vendor_name": "Cobalt Ridge LLC", "terms": "Net 30"})

    def _scan_pdf(self) -> bytes:
        from PIL import Image
        buf = io.BytesIO()
        imgs = [Image.new("RGB", (200, 260), (250, 250, 250)) for _ in range(2)]
        imgs[0].save(buf, "PDF", save_all=True, append_images=imgs[1:], resolution=30.0)
        return buf.getvalue()

    def test_scanned_pages_go_to_image_reader(self):
        fake = FakeImages()
        p = self.read(self._scan_pdf(), images=fake, path="legal/scan.pdf")
        self.assertEqual([(c[1], c[2], c[3]) for c in fake.calls], [("legal/scan.pdf", 1, 2), ("legal/scan.pdf", 2, 2)])
        self.assertTrue(all(c[0] == b"\x89PNG\r\n\x1a\n" for c in fake.calls))
        self.assertEqual([(b.kind, b.text, b.locator) for b in p.blocks],
                         [("image_text", "SCANNED TEXT 1/2", "page 1"), ("image_text", "SCANNED TEXT 2/2", "page 2")])
        self.assertAlmostEqual(p.cost_usd, 0.02)

    def test_scanned_page_without_image_reader(self):
        p = self.read(self._scan_pdf())
        self.assertEqual([(b.kind, b.text, b.locator, b.tags) for b in p.blocks],
                         [("page_unread", "[image-only page not read]", "page 1", ["needs-image-reader"]),
                          ("page_unread", "[image-only page not read]", "page 2", ["needs-image-reader"])])
        self.assertIn("page 1: image-only page, no image reader set", p.notes)

    def test_encrypted_and_broken(self):
        import pypdf
        w = pypdf.PdfWriter(clone_from=io.BytesIO(make_pdf([{"lines": [(72, 720, "secret")]}])))
        w.encrypt(user_password="pw", owner_password="owner", algorithm="RC4-128")
        buf = io.BytesIO()
        w.write(buf)
        with self.assertRaisesRegex(ReadError, "password"):
            self.read(buf.getvalue())
        with self.assertRaisesRegex(ReadError, "broken"):
            self.read(b"%PDF-1.4\nthis is not a pdf at all")

    @unittest.skipUnless(HAVE_RAW, "data/raw missing")
    def test_real_credit_memo_and_copy(self):
        p, kind, name = real(f"{RAW}/ap_vendor_invoices/Cobalt_Ridge_Colocation/2021/CM-2021-0917.pdf")
        self.assertEqual((kind, name), ("pdf", "pdf_pages"))
        self.assertIn("Number: CM-2021-0917\nDate: 09/30/2021", p.blocks[0].text)
        self.assertTrue(p.blocks[0].text.endswith("TOTAL USD -1,850.00"))
        p, _k, _n = real(f"{RAW}/ap_vendor_invoices/Cobalt_Ridge_Colocation/2021/CRC-202106-715_copy.pdf")
        self.assertIn("TOTAL USD 7,240.92", p.blocks[0].text)
        self.assertIn("[angled text: COPY - REISSUED]", p.blocks[0].text)
        p, _k, _n = real(f"{RAW}/ap_vendor_invoices/vendor_setup_Cobalt_Ridge_2017.pdf")
        self.assertEqual(block(p, "form_field").fields["terms"], "Net 30")


# ============================================================== DOCX

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx_base():
    from docx import Document
    doc = Document()
    doc.add_heading("Order Form", 0)
    doc.add_paragraph("Customer: Acme Ltd.")
    t = doc.add_table(rows=1, cols=3)
    for c, h in zip(t.rows[0].cells, ["Item", "Qty", "Unit price"]):
        c.text = h
    r = t.add_row().cells
    r[0].text, r[1].text, r[2].text = "Ops Cloud Pro", "18", "39.00"
    doc.add_heading("Pricing", 1)
    doc.add_paragraph("Price is CHANGEME per seat.")
    p = doc.add_paragraph()
    p.add_run("Payment Terms").bold = True
    doc.add_paragraph("Net 30 from invoice date.")
    doc.sections[0].header.paragraphs[0].text = "CONFIDENTIAL"
    doc.sections[0].footer.paragraphs[0].text = "Page footer v2"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _patch_zip(data: bytes, changes: dict[str, bytes]) -> bytes:
    zin = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for n in zin.namelist():
            zout.writestr(n, changes.pop(n, zin.read(n)))
        for n, b in changes.items():
            zout.writestr(n, b)
    return out.getvalue()


def _docx_tracked() -> bytes:
    data = _docx_base()
    doc = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    old = "<w:r><w:t>Price is CHANGEME per seat.</w:t></w:r>"
    assert old in doc
    new = ('<w:r><w:t xml:space="preserve">Price is </w:t></w:r>'
           '<w:del w:id="1" w:author="Abigail Fenwick" w:date="2023-08-20T10:00:00Z"><w:r><w:delText>$41.00</w:delText></w:r></w:del>'
           '<w:ins w:id="2" w:author="Abigail Fenwick" w:date="2023-08-20T10:00:00Z"><w:r><w:t>$39.00</w:t></w:r></w:ins>'
           '<w:commentRangeStart w:id="0"/><w:r><w:t xml:space="preserve"> per seat.</w:t></w:r><w:commentRangeEnd w:id="0"/>'
           '<w:r><w:commentReference w:id="0"/></w:r>')
    doc = doc.replace(old, new)
    comments = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{W_NS}">'
                '<w:comment w:id="0" w:author="Renata Esposito" w:date="2023-08-21T09:00:00Z" w:initials="RE">'
                '<w:p><w:r><w:t>Is $39 approved by Finance?</w:t></w:r></w:p></w:comment></w:comments>')
    return _patch_zip(data, {"word/document.xml": doc.encode("utf-8"), "word/comments.xml": comments.encode("utf-8")})


class DocxTests(unittest.TestCase):
    def read(self, data):
        from harness.parse.readers.docx_reader import DocxReader
        return DocxReader().read(data, "legal/form.docx", ReadContext(root=ROOT))

    def test_sections_table_header_footer(self):
        data = _docx_base()
        self.assertEqual(sniff(data), "docx")
        p = self.read(data)
        secs = [(b.locator, b.text) for b in p.blocks if b.kind == "section"]
        self.assertEqual(secs, [
            ("section 'Order Form'", "Order Form\nCustomer: Acme Ltd.\n[table 1: Item, Qty, Unit price]"),
            ("section 'Pricing'", "Pricing\nPrice is CHANGEME per seat."),
            ("section 'Payment Terms'", "Payment Terms\nNet 30 from invoice date."),
        ])
        self.assertIn("bold-heading", p.blocks[2].tags)
        t = p.tables[0]
        self.assertEqual((t.name, t.columns, t.rows, t.lines),
                         ("table 1", ["Item", "Qty", "Unit price"], [["Ops Cloud Pro", "18", "39.00"]], ["row 2"]))
        tt = block(p, "table_text")
        self.assertEqual((tt.text, tt.locator), ("Item: Ops Cloud Pro; Qty: 18; Unit price: 39.00", "table 1"))
        self.assertEqual((block(p, "header").text, block(p, "footer").text), ("CONFIDENTIAL", "Page footer v2"))

    def test_tracked_changes_and_comments(self):
        p = self.read(_docx_tracked())
        sec = next(b for b in p.blocks if b.locator == "section 'Pricing'")
        self.assertEqual(sec.text, "Pricing\nPrice is $39.00 per seat.")
        self.assertIn("tracked-changes", sec.tags)
        tc = block(p, "tracked_change")
        self.assertEqual(tc.text, "Price is [deleted: $41.00]$39.00 per seat.")
        self.assertEqual(tc.fields["changes"], [
            {"type": "deletion", "text": "$41.00", "author": "Abigail Fenwick", "date": "2023-08-20T10:00:00Z"},
            {"type": "insertion", "text": "$39.00", "author": "Abigail Fenwick", "date": "2023-08-20T10:00:00Z"}])
        cm = block(p, "comment")
        self.assertEqual(cm.text, 'Comment by Renata Esposito on " per seat.":\nIs $39 approved by Finance?')
        self.assertEqual((cm.fields["author"], cm.fields["section"]), ("Renata Esposito", "section 'Pricing'"))

    def test_not_a_zip(self):
        with self.assertRaises(ReadError):
            self.read(b"PK\x03\x04 broken")

    @unittest.skipUnless(HAVE_RAW, "data/raw missing")
    def test_real_order_form(self):
        rel = next(p for p in sorted((ROOT / RAW / "legal_contracts/docx").glob("*.docx")))
        p, kind, name = real(str(rel.relative_to(ROOT)))
        self.assertEqual((kind, name), ("docx", "docx"))
        self.assertEqual(p.blocks[0].locator, "section 'Order Form'")
        self.assertIn("Governed by the Master Subscription Agreement", p.blocks[0].text)
        self.assertEqual(p.tables[0].columns, ["Item", "Qty", "Unit price", "Currency"])


# ============================================================== PPTX

P_NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
       'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _sp(ph: str | None, paras: list[str]) -> str:
    phx = f'<p:ph type="{ph}"/>' if ph else ""
    ps = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in paras)
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="s"/><p:cNvSpPr/><p:nvPr>{phx}</p:nvPr></p:nvSpPr>'
            f"<p:spPr/><p:txBody><a:bodyPr/>{ps}</p:txBody></p:sp>")


def make_pptx() -> bytes:
    tbl = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4" name="t"/><p:cNvGraphicFramePr/><p:nvPr/>'
           '</p:nvGraphicFramePr><p:xfrm/><a:graphic><a:graphicData><a:tbl>'
           '<a:tr><a:tc><a:txBody><a:p><a:r><a:t>Metric</a:t></a:r></a:p></a:txBody></a:tc>'
           '<a:tc><a:txBody><a:p><a:r><a:t>Q4</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
           '<a:tr><a:tc><a:txBody><a:p><a:r><a:t>ARR</a:t></a:r></a:p></a:txBody></a:tc>'
           '<a:tc><a:txBody><a:p><a:r><a:t>$30.36M</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
           "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>")
    s1 = f'<p:sld {P_NS}><p:cSld><p:spTree>{_sp("title", ["Headline metrics"])}{_sp(None, ["ARR: up", "NRR: 104%"])}{tbl}</p:spTree></p:cSld></p:sld>'
    s2 = f'<p:sld {P_NS} show="0"><p:cSld><p:spTree>{_sp("ctrTitle", ["Backup slide"])}{_sp("body", ["Do not present"])}</p:spTree></p:cSld></p:sld>'
    notes = f'<p:notes {P_NS}><p:cSld><p:spTree>{_sp("sldImg", [])}{_sp("body", ["Say contracted ARR."])}</p:spTree></p:cSld></p:notes>'
    pres = (f'<p:presentation {P_NS}><p:sldIdLst><p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/>'
            "</p:sldIdLst></p:presentation>")
    rels = lambda items: ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                          + "".join(f'<Relationship Id="{i}" Type="{REL}/{t}" Target="{g}"/>' for i, t, g in items)
                          + "</Relationships>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("ppt/presentation.xml", pres)
        # slide order comes from sldIdLst: rId3 (slideB.xml) first
        z.writestr("ppt/_rels/presentation.xml.rels", rels([("rId2", "slide", "slides/slideA.xml"),
                                                           ("rId3", "slide", "slides/slideB.xml")]))
        z.writestr("ppt/slides/slideB.xml", s1)
        z.writestr("ppt/slides/slideA.xml", s2)
        z.writestr("ppt/slides/_rels/slideB.xml.rels", rels([("rId1", "notesSlide", "../notesSlides/notesSlide1.xml")]))
        z.writestr("ppt/notesSlides/notesSlide1.xml", notes)
    return buf.getvalue()


class PptxTests(unittest.TestCase):
    def read(self, data):
        from harness.parse.readers.pptx_reader import PptxReader
        return PptxReader().read(data, "board/deck.pptx", ReadContext(root=ROOT))

    def test_slides_notes_table_hidden(self):
        data = make_pptx()
        self.assertEqual(sniff(data), "pptx")
        p = self.read(data)
        got = [(b.kind, b.locator, b.text, b.tags) for b in p.blocks]
        self.assertEqual(got, [
            ("table_text", "slide 1 table 1", "Metric: ARR; Q4: $30.36M", []),
            ("slide", "slide 1", "Headline metrics\nARR: up\nNRR: 104%\nMetric: ARR; Q4: $30.36M", []),
            ("notes", "slide 1 notes", "Say contracted ARR.", []),
            ("slide", "slide 2", "Backup slide\nDo not present", ["hidden-slide"]),
        ])
        self.assertEqual(p.blocks[1].fields["title"], "Headline metrics")
        t = p.tables[0]
        self.assertEqual((t.name, t.columns, t.rows, t.lines), ("slide 1 table 1", ["Metric", "Q4"], [["ARR", "$30.36M"]], ["row 2"]))
        self.assertIn("1 hidden slides", p.notes)

    def test_not_a_deck(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("ppt/other.xml", "<x/>")
        with self.assertRaises(ReadError):
            self.read(buf.getvalue())

    @unittest.skipUnless(HAVE_RAW, "data/raw missing")
    def test_real_board_deck(self):
        p, kind, name = real(f"{RAW}/board_and_finance/Board_Deck_Q4_2019_FINAL.pptx")
        self.assertEqual((kind, name), ("pptx", "pptx"))
        s2 = next(b for b in p.blocks if b.locator == "slide 2")
        self.assertTrue(s2.text.startswith("Headline metrics\nARR: $30.36M (contracted)"))
        self.assertIn("signed-not-started", next(b for b in p.blocks if b.locator == "slide 2 notes").text)
        p, _k, _n = real(f"{RAW}/board_and_finance/Kestrel_Integration_Plan_2021.pptx")
        s3 = next(b for b in p.blocks if b.locator == "slide 3")
        self.assertEqual(s3.fields["title"], "Project Lantern")


# ============================================================== XLSX

def make_xlsx(epoch1904: bool = False) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import PatternFill
    from openpyxl.utils.datetime import CALENDAR_MAC_1904
    wb = Workbook()
    if epoch1904:
        wb.epoch = CALENDAR_MAC_1904
    ws = wb.active
    ws.title = "Budget"
    ws.append(["FY2024 Budget (approved)"])
    ws.append(["Dept", "Q1", "Q2", "FY", "Start"])
    ws.append(["Eng", 100, 250.5, "=SUM(B3:C3)", date(2015, 5, 1)])
    ws.append(["Sales", 7, 3, "=SUM(B4:C4)", datetime(2015, 6, 2, 9, 30)])
    ws.merge_cells("A1:E1")
    ws["A3"].comment = Comment("check with Finance", "idelacroix")
    ws["A4"].fill = PatternFill("solid", fgColor="FFFF00")
    hid = wb.create_sheet("secret")
    hid.append(["Account", "ARR"])
    hid.append(["Wexford", 19375.2])
    hid.sheet_state = "hidden"
    notes = wb.create_sheet("notes")
    notes["A1"] = "Open issues:"
    notes["A2"] = 42
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class XlsxTests(unittest.TestCase):
    def read(self, data):
        from harness.parse.readers.xlsx import XlsxReader
        return XlsxReader().read(data, "fin/budget.xlsx", ReadContext(root=ROOT))

    def test_tables_formulas_hidden_comments(self):
        data = make_xlsx()
        self.assertEqual(sniff(data), "xlsx")
        p = self.read(data)
        t = p.tables[0]
        self.assertEqual(t.name, "Budget")
        self.assertEqual(t.columns, ["Dept", "Q1", "Q2", "FY", "Start", "_formulas", "_highlight"])
        self.assertEqual(t.rows, [
            ["Eng", 100, 250.5, None, "2015-05-01", "D3=SUM(B3:C3) (no cached value)", None],
            ["Sales", 7, 3, None, "2015-06-02 09:30:00", "D4=SUM(B4:C4) (no cached value)", "yellow (FFFF00)"]])
        self.assertEqual(t.lines, ["row 3", "row 4"])
        self.assertEqual(t.tags, ["formula-no-cached-value", "highlighted-cells"])
        sheet = next(b for b in p.blocks if b.kind == "sheet" and b.fields["sheet"] == "Budget")
        self.assertEqual(sheet.locator, "sheet Budget rows 1-4")
        self.assertEqual(sheet.text.splitlines(), [
            "Sheet Budget",
            "row 1: FY2024 Budget (approved)",
            "row 2: Dept | Q1 | Q2 | FY | Start",
            "row 3: Dept: Eng; Q1: 100; Q2: 250.5; FY: [=SUM(B3:C3), no cached value]; Start: 2015-05-01",
            "row 4: Dept: Sales; Q1: 7; Q2: 3; FY: [=SUM(B4:C4), no cached value]; Start: 2015-06-02 09:30:00"
            " [highlighted yellow (FFFF00)]"])
        self.assertEqual(sheet.fields["merged"], ["A1:E1"])
        f = next(b for b in p.blocks if b.kind == "formulas")
        self.assertEqual(f.text, "Formulas on sheet Budget\nD3: =SUM(B3:C3) (no cached value)\nD4: =SUM(B4:C4) (no cached value)")
        hid = p.tables[1]
        self.assertEqual((hid.name, hid.columns, hid.rows, hid.tags), ("secret", ["Account", "ARR"], [["Wexford", 19375.2]], ["hidden-sheet"]))
        notes = p.tables[2]
        self.assertEqual((notes.columns, notes.rows, notes.lines), (["A"], [["Open issues:"], [42]], ["row 1", "row 2"]))
        cm = block(p, "comment")
        self.assertEqual((cm.text, cm.locator, cm.fields["author"]), ("check with Finance", "sheet Budget cell A3", "idelacroix"))
        self.assertIn("sheet secret is hidden", p.notes)
        self.assertTrue(any("2 formulas saved without a cached value" in n for n in p.notes))
        self.assertTrue(any("merged cells A1:E1" in n for n in p.notes))
        self.assertEqual(p.blocks[0].kind, "table_summary")
        self.assertIn("Sheet secret (hidden): 1 data rows, columns Account, ARR; header row 1.", p.blocks[0].text)

    def test_1904_dates(self):
        p = self.read(make_xlsx(epoch1904=True))
        self.assertEqual(p.tables[0].rows[0][4], "2015-05-01")
        self.assertIn("date-1904", p.tables[0].tags)
        self.assertTrue(any("1904 date system" in n for n in p.notes))

    def test_big_sheet_summary(self):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["id", "name"])
        for i in range(100):
            ws.append([i, f"n{i}"])
        buf = io.BytesIO()
        wb.save(buf)
        p = self.read(buf.getvalue())
        self.assertEqual(len(p.tables[0].rows), 100)
        self.assertNotIn("sheet", kinds(p))
        s = [b for b in p.blocks if b.kind == "table_summary" and b.locator == "sheet Sheet"][0]
        self.assertIn("100 rows; columns: id, name", s.text)
        self.assertIn("row 2: id: 0; name: n0", s.text)

    @unittest.skipUnless(HAVE_RAW, "data/raw missing")
    def test_real_workbooks(self):
        p, kind, name = real(f"{RAW}/renewals/Q3_2025_renewals_tracker.xlsx")
        self.assertEqual((kind, name), ("xlsx", "xlsx"))
        risk = next(t for t in p.tables if t.name == "at_risk")
        self.assertIn("hidden-sheet", risk.tags)
        self.assertIn("Pinecrest Health Partners Group", [r[0] for r in risk.rows])
        self.assertIn("formula-no-cached-value", next(t for t in p.tables if t.name == "Summary").tags)
        p, _k, _n = real(f"{RAW}/implementations/Onboarding_Tracker_2015 (Mac).xlsx")
        t = p.tables[0]
        row = next(r for r in t.rows if r[0] == "Westbrook Restoration Holdings")
        self.assertEqual(row[t.columns.index("Go-live")], "2015-05-01")
        p, _k, _n = real(f"{RAW}/board_and_finance/FY2019_ARR_close_finance.xlsx")
        self.assertIn("row 5: Live ARR 12/31/2019 | 29553859.06", p.blocks[1].text)


# ============================================================== RTF

RTF_SAMPLE = (
    rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0\froman Times New Roman;}}"
    rb"{\colortbl;\red255\green0\blue0;}"
    rb"{\stylesheet{\s0 Normal;}{\s1\b heading 1;}}"
    rb"{\*\generator Riched20 10.0;}"
    rb"{\info{\title Caf\'e9 memo}{\author J. Doe}{\creatim\yr2019\mo11\dy4\hr9\min5}}"
    rb"\f0\fs24 MEMORANDUM\par" b"\r\n"
    rb"To: All Staff\line Re: Caf\'e9 prices\par" b"\r\n"
    rb"\pard\s1 Pricing\par" b"\r\n"
    rb"\pard Price is \u8364?40 per seat.\tab Net 30.\par" b"\r\n"
    rb"{\b Open questions}\par" b"\r\n"
    rb"Ask {\*\bkmkstart x}Finance\{really\}.\par}"
)


class RtfTests(unittest.TestCase):
    def read(self, data):
        from harness.parse.readers.rtf import RtfReader
        return RtfReader().read(data, "memos/m.rtf", ReadContext(root=ROOT))

    def test_text_sections_info(self):
        self.assertEqual(sniff(RTF_SAMPLE), "rtf")
        p = self.read(RTF_SAMPLE)
        got = [(b.kind, b.locator, b.text) for b in p.blocks]
        self.assertEqual(got, [
            ("section", "section 'MEMORANDUM'", "MEMORANDUM\nTo: All Staff\nRe: Café prices"),
            ("section", "section 'Pricing'", "Pricing\nPrice is €40 per seat.\tNet 30."),
            ("section", "section 'Open questions'", "Open questions\nAsk Finance{really}."),
            ("properties", "document properties", "title: Café memo\nauthor: J. Doe\ncreated: 2019-11-04 09:05"),
        ])
        self.assertEqual(p.blocks[0].fields["title"], "Café memo")

    def test_unicode_skip_count_and_codepage(self):
        data = rb"{\rtf1\ansi\ansicpg1251\uc2 \'cf\'f0\'e8\'e2\'e5\'f2 \u1044??\u1046\'3f\'3f!\par}"
        p = self.read(data)
        self.assertEqual(p.blocks[0].text, "Привет ДЖ!")

    def test_not_rtf(self):
        with self.assertRaises(ReadError):
            self.read(b"hello")

    @unittest.skipUnless(HAVE_RAW, "data/raw missing")
    def test_real_memos(self):
        p, kind, name = real(f"{RAW}/memos/Classic_EOL_memo_DRAFT_v2.rtf")
        self.assertEqual((kind, name), ("rtf", "rtf"))
        self.assertEqual(p.blocks[0].locator, "section 'DRAFT - NOT FOR DISTRIBUTION'")
        self.assertIn("receive a 20% credit on Ops Cloud fees for 12 months", p.blocks[0].text)
        self.assertEqual(p.blocks[0].fields["author"], "mokonkwohale")
        p, kind, name = real(f"{RAW}/misc_unsorted/renewal notes.doc")
        self.assertEqual((kind, name), ("rtf", "rtf"))
        self.assertEqual(p.blocks[0].text, "Renewal notes - see CRM.")


if __name__ == "__main__":
    unittest.main()
