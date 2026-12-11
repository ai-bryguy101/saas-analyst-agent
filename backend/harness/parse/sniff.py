"""Find a file's real type from its first bytes, not from its name.

The mock data has an HTML login page saved as contract_scan.pdf, a CSV saved
as "Q3 numbers.xlsx" and an RTF saved as "renewal notes.doc". Names lie; bytes
do not. The extension is used only to break a tie between text formats that
look alike (and never to pick a binary reader on its own)."""
from __future__ import annotations

import io
import json
import re
import zipfile

from harness.parse.textcodec import decode

MAGIC = [
    (b"%PDF", "pdf"),
    (b"\x1f\x8b", "gzip"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
    (b"{\\rtf", "rtf"),
    (b"PAR1", "parquet"),
    (b"Obj\x01", "avro"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
    (b"\x00\x00\x02\x00\x06\x04", "wk1"),     # Lotus 1-2-3 BOF record, WK1 version
    (b"\x00\x00\x02\x00\x04\x04", "wk1"),     # WKS
]


def _zip_kind(data: bytes) -> str:
    try:
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    except zipfile.BadZipFile:
        return "binary"
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.bin" in names:
        return "xlsb"
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "ppt/presentation.xml" in names:
        return "pptx"
    return "zip"


def _ole_kind(data: bytes) -> str:
    if "EncryptedPackage".encode("utf-16-le") in data:
        return "encrypted_office"
    # The stream names sit in the directory sectors in UTF-16.
    if "Workbook".encode("utf-16-le") in data or "Book".encode("utf-16-le") in data:
        return "xls"
    if "WordDocument".encode("utf-16-le") in data:
        return "doc"
    return "ole"


def _is_dbf(data: bytes) -> bool:
    if len(data) < 64 or data[0] not in (0x03, 0x83, 0x8B, 0xF5, 0x30):
        return False
    hdr = int.from_bytes(data[8:10], "little")
    rec = int.from_bytes(data[10:12], "little")
    month, day = data[2], data[3]
    return 1 <= month <= 12 and 1 <= day <= 31 and 33 <= hdr < len(data) + 1 \
        and (hdr - 33) % 32 == 0 and rec > 0 and data[hdr - 1] == 0x0D


def _text_kind(text: str, name: str) -> str:
    s = text.lstrip("﻿ \t\r\n")
    head = s[:4000]
    low = head.lower()
    if not s:
        return "empty"
    if s.startswith("WEBVTT"):
        return "vtt"
    if s.startswith("BEGIN:VCALENDAR"):
        return "ics"
    if s.startswith("BEGIN:VCARD"):
        return "vcf"
    if s.startswith("ISA") and len(s) > 106 and not s[3].isalnum():
        return "edi_x12"
    if s.startswith("MSH|") or s.startswith("\x0bMSH|"):
        return "hl7"
    if s.startswith("!TRNS") or s.startswith("!ACCNT") or s.startswith("!HDR"):
        return "iif"
    body = "\n".join(ln for ln in s.splitlines()[:30] if not ln.startswith("#"))
    if re.match(r"\s*(version: 1\s*\n)?\s*dn::? ", body):
        return "ldif"
    if s.startswith("From ") and re.search(r"^(From|Subject|Date):", head, re.M | re.I):
        return "mbox"
    if re.match(r"([A-Za-z-]+: .*\n([ \t].*\n)*)+", s[:1500]) and re.search(r"^(From|Message-ID|Subject):", head, re.M | re.I) \
            and re.search(r"^(To|Date):", head, re.M | re.I):
        return "eml"
    if "mysql dump" in low or re.search(r"^insert into `", head, re.M | re.I):
        return "sql_dump"
    if s.startswith("<"):
        if "<mxfile" in head:
            return "drawio"
        if "ocr_page" in head or "ocrx_word" in head:
            return "hocr"
        if low.startswith("<!doctype html") or "<html" in low[:500]:
            return "html"
        return "xml"
    if s[0] in "[{":
        try:
            json.loads(s.replace("NaN", "null").replace("Infinity", "null"))
            return "json"
        except ValueError:
            pass
        lines = [ln for ln in s.splitlines()[:20] if ln.strip()]
        if len(lines) > 1 and all(ln.lstrip()[:1] == "{" and ln.rstrip()[-1:] == "}" for ln in lines[:-1]):
            return "jsonl"
        if re.match(r'[\[{]\s*(["{\[\]}]|-?\d)', s):
            return "json"      # broken or cut-off JSON: the JSON reader salvages it
    if "\f" in s[:20000]:
        return "text"          # print-to-file report: pages split by form feeds
    if _looks_delimited(s, name, min_cols=4):
        return "csv"
    if _looks_log(s):
        return "log"
    if _looks_delimited(s, name):
        return "csv"
    return "text"


_LOGLINE = re.compile(r"^(\[?\d{4}-\d\d-\d\d[ T]\d\d:\d\d|[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d|"
                      r"\d{1,3}(\.\d{1,3}){3} - \S+ \[)")


def _looks_log(s: str) -> bool:
    lines = [ln for ln in s.splitlines()[:50] if ln.strip()]
    return len(lines) >= 3 and sum(bool(_LOGLINE.match(ln)) for ln in lines) / len(lines) >= 0.6


def _looks_delimited(s: str, name: str, min_cols: int = 2) -> bool:
    """Parse a sample with the csv module for each common delimiter. A steady
    field count over many records means a table (quoted fields may hold
    commas and line breaks, which plain line counting gets wrong)."""
    import csv
    body = "\n".join(ln for ln in s[:60000].splitlines() if not ln.startswith("#"))
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if len(lines) < 2:
        return name.lower().endswith((".csv", ".tsv")) and "," in s
    for d in [",", ";", "\t", "|"]:
        try:
            recs = list(csv.reader(body.splitlines()[:400], delimiter=d))
        except csv.Error:
            continue
        recs = [r for r in recs if any(x.strip() for x in r)]
        # rows with an open quote span lines; csv.reader on a list of lines
        # handles that, so short records are title rows or trailing totals
        widths = [len(r) for r in recs[:200]]
        if not widths:
            continue
        common = max(set(widths), key=widths.count)
        if common >= min_cols and widths.count(common) / len(widths) >= 0.7:
            avg = sum(len(x) for x in lines[:40]) / min(len(lines), 40)
            if d != "," or avg < 2000:
                return True
    return False


def _is_ebcdic(data: bytes) -> bool:
    """Mainframe files: EBCDIC (cp037) records with no line breaks. In EBCDIC
    a space is 0x40, letters sit in 0xC1-0xE9 and digits in 0xF0-0xF9."""
    sample = data[:8000]
    if b"\n" in sample or len(sample) < 80:
        return False
    hits = sum(1 for b in sample if b == 0x40 or 0xC1 <= b <= 0xE9 or 0xF0 <= b <= 0xF9 or 0x81 <= b <= 0xA9)
    return hits / len(sample) > 0.6


def sniff(data: bytes, name: str = "") -> str:
    """The file's type from its bytes. `name` only breaks ties between text formats."""
    if not data:
        return "empty"
    if b"%PDF-" in data[:1024]:
        return "pdf"                        # the PDF spec allows junk before the header
    if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{\\rtf"):
        return "rtf"
    for magic, kind in MAGIC:
        if data.startswith(magic):
            if kind == "ole":
                return _ole_kind(data)
            return kind
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        return _zip_kind(data)
    if _is_dbf(data):
        return "dbf"
    if _is_ebcdic(data):
        return "ebcdic"
    sample = data[:65536]
    text, _enc, _ = decode(sample)
    printable = sum(1 for c in text[:4000] if c.isprintable() or c in "\r\n\t\f\x0b")
    if text and printable / max(1, len(text[:4000])) > 0.95:
        return _text_kind(text, name)
    return "binary"
