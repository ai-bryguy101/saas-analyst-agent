"""Machine-to-machine message formats: ANSI X12 EDI and HL7 v2.

X12: separators come from the ISA header (element separator = 4th byte,
component separator = ISA16, segment terminator = the byte after ISA16).
One block per transaction set (ST..SE) rendered in words, plus a table of
PO1 line items.

HL7 v2: MLLP framing (0x0B ... 0x1C 0x0D) is stripped, segments end in CR.
One block per message. Resends (same MSH-10 control id as an earlier
message) and A13 "cancel discharge" messages are tagged."""
from __future__ import annotations

import re
from datetime import datetime

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, kv_text, reader
from harness.parse.textcodec import decode

# =============================================================================== X12

TX_NAMES = {"850": "Purchase Order", "855": "Purchase Order Acknowledgment", "856": "Advance Ship Notice",
            "810": "Invoice", "820": "Payment Order/Remittance", "997": "Functional Acknowledgment",
            "860": "Purchase Order Change", "865": "PO Change Acknowledgment", "832": "Price/Sales Catalog",
            "846": "Inventory Inquiry/Advice", "940": "Warehouse Shipping Order", "214": "Shipment Status"}
BEG_PURPOSE = {"00": "Original", "01": "Cancellation", "04": "Change", "05": "Replace", "06": "Confirmation",
               "07": "Duplicate"}
BEG_TYPE = {"SA": "Stand-alone order", "BK": "Blanket order", "RL": "Release", "DS": "Drop ship", "NE": "New order",
            "KN": "Purchase order"}
N1_ROLES = {"BY": "Buyer", "ST": "Ship to", "BT": "Bill to", "SE": "Selling party", "VN": "Vendor", "SF": "Ship from",
            "RI": "Remit to", "SU": "Supplier", "PE": "Payee", "PR": "Payer"}
ID_QUAL = {"VP": "vendor part", "BP": "buyer part", "IN": "buyer item", "VN": "vendor item", "UP": "UPC",
           "SK": "SKU", "MG": "manufacturer part", "PI": "purchaser item", "EN": "EAN"}
DTM_QUAL = {"002": "Delivery requested", "010": "Requested ship", "011": "Shipped", "037": "Ship not before",
            "038": "Ship no later", "063": "Do not deliver after", "064": "Do not deliver before", "017": "Estimated delivery"}


def _x12_date(s: str) -> str:
    s = s.strip()
    try:
        if len(s) == 8:
            return datetime.strptime(s, "%Y%m%d").date().isoformat()
        if len(s) == 6:
            return datetime.strptime(s, "%y%m%d").date().isoformat()
    except ValueError:
        pass
    return s


def x12_separators(text: str) -> tuple[str, str, str]:
    """(element separator, component separator, segment terminator)."""
    s = text.lstrip("﻿ \r\n\t")
    if not s.startswith("ISA") or len(s) < 106:
        raise ReadError("edi_x12: no ISA header")
    el = s[3]
    pos = -1
    for _ in range(16):
        pos = s.find(el, pos + 1)
        if pos < 0:
            raise ReadError("edi_x12: ISA header has fewer than 16 elements")
    comp = s[pos + 1]
    term = s[pos + 2]
    if term in "\r\n":
        term = "\n"
    return el, comp, term


def _num(s: str):
    try:
        f = float(s)
    except (TypeError, ValueError):
        return s or None
    return int(f) if f.is_integer() and "." not in s else f


def _render_segment(tag: str, e: list[str], comp: str) -> str:
    g = lambda i: e[i].strip() if i < len(e) else ""          # noqa: E731  e[1] = first element
    if tag == "ISA":
        return (f"Interchange from {g(6)} ({g(5)}) to {g(8)} ({g(7)}), date {_x12_date(g(9))} {g(10)[:2]}:{g(10)[2:]}, "
                f"control {g(13)}, version {g(12)}, {'production' if g(15) == 'P' else 'test' if g(15) == 'T' else g(15)}")
    if tag == "GS":
        return f"Functional group {g(1)} from {g(2)} to {g(3)}, date {_x12_date(g(4))}, control {g(6)}, version {g(8)}"
    if tag == "ST":
        return f"Transaction set {g(1)} ({TX_NAMES.get(g(1), 'unknown type')}), control {g(2)}"
    if tag == "BEG":
        return (f"Purchase order {g(3)}" + (f" release {g(4)}" if g(4) else "") + f", dated {_x12_date(g(5))}, "
                f"{BEG_PURPOSE.get(g(1), 'purpose ' + g(1))}, {BEG_TYPE.get(g(2), 'type ' + g(2))}")
    if tag == "N1":
        s = f"{N1_ROLES.get(g(1), g(1))}: {g(2)}"
        if g(4):
            s += f" (id {g(4)}, qualifier {g(3)})"
        return s
    if tag == "PO1":
        qty, unit, price = g(2), g(3), g(4)
        ids = []
        for i in range(6, len(e) - 1, 2):
            if g(i) or g(i + 1):
                ids.append(f"{ID_QUAL.get(g(i), g(i))} {g(i + 1)}")
        total = ""
        try:
            total = f" = {float(qty) * float(price):,.2f}"
        except ValueError:
            pass
        return f"Line {g(1)}: {qty} {unit} at {price}{total}" + (f", {', '.join(ids)}" if ids else "")
    if tag == "CTT":
        return f"Transaction totals: {g(1)} line items" + (f", hash total {g(2)}" if g(2) else "")
    if tag == "SE":
        return f"End of transaction set {g(2)}: {g(1)} segments"
    if tag == "GE":
        return f"End of group {g(2)}: {g(1)} transaction sets"
    if tag == "IEA":
        return f"End of interchange {g(2)}: {g(1)} groups"
    if tag == "DTM":
        return f"Date: {DTM_QUAL.get(g(1), g(1))} {_x12_date(g(2))}"
    if tag == "REF":
        return f"Reference {g(1)}: {g(2)}" + (f" ({g(3)})" if g(3) else "")
    if tag == "PER":
        return f"Contact ({g(1)}): {g(2)}" + "".join(f", {g(i)} {g(i + 1)}" for i in (3, 5, 7) if g(i + 1))
    if tag == "PID":
        return f"Description: {g(5)}"
    if tag == "CUR":
        return f"Currency: {g(2)} ({g(1)})"
    if tag == "N3":
        return f"Address: {' '.join(x for x in (g(1), g(2)) if x)}"
    if tag == "N4":
        return f"City/state/zip: {g(1)}, {g(2)} {g(3)} {g(4)}".rstrip()
    if tag == "ITD":
        return f"Terms: {' '.join(x for x in e[1:] if x.strip())}"
    return f"{tag}: " + " | ".join(x.replace(comp, " ") for x in e[1:])


@reader
class EdiX12Reader(Reader):
    name = "edi_x12"
    version = 1
    types = ("edi_x12",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, _enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        el, comp, term = x12_separators(text)
        raw = text.lstrip("﻿ \r\n\t")
        segs = [s.strip("\r\n \t") for s in raw.split(term)]
        segs = [s for s in segs if s]
        isa = gs = None
        lines_t = Table("po_lines", ["po_number", "po_date", "transaction_control", "line", "quantity", "unit",
                                     "unit_price", "extended_amount", "price_basis", "product_ids", "buyer"])
        cur = None
        n_tx = 0
        for idx, seg in enumerate(segs, 1):
            e = seg.split(el)
            tag = e[0].strip().upper()
            if tag == "ISA":
                isa = e
                continue
            if tag == "GS":
                gs = e
                continue
            if tag == "ST":
                if cur is not None:
                    out.notes.append(f"transaction {cur['control']} has no SE before segment {idx}")
                    out.blocks.append(self._block(cur, isa, gs, comp, out, None))
                cur = {"start": idx, "segs": [(idx, tag, e)], "control": e[2] if len(e) > 2 else "",
                       "type": e[1] if len(e) > 1 else ""}
                n_tx += 1
                continue
            if cur is None:
                continue
            cur["segs"].append((idx, tag, e))
            if tag == "SE":
                out.blocks.append(self._block(cur, isa, gs, comp, out, lines_t))
                cur = None
        if cur is not None:
            out.notes.append(f"transaction {cur['control']} is cut off (no SE)")
            out.blocks.append(self._block(cur, isa, gs, comp, out, lines_t))
        if not n_tx:
            raise ReadError("edi_x12: no ST transaction sets")
        if lines_t.rows:
            out.tables.append(lines_t)
        return out

    def _block(self, cur, isa, gs, comp, out: Parsed, lines_t: Table | None) -> Block:
        g = lambda e, i: e[i].strip() if e and i < len(e) else ""   # noqa: E731
        text_lines = []
        if isa:
            text_lines.append(_render_segment("ISA", isa, comp))
        if gs:
            text_lines.append(_render_segment("GS", gs, comp))
        fields = {"transaction_set": cur["type"], "transaction_name": TX_NAMES.get(cur["type"]),
                  "control_number": cur["control"], "sender_id": g(isa, 6), "receiver_id": g(isa, 8),
                  "interchange_date": _x12_date(g(isa, 9)) if isa else None,
                  "interchange_control": g(isa, 13), "usage": g(isa, 15)}
        po_lines = []
        names = {}
        po = po_date = None
        for idx, tag, e in cur["segs"]:
            text_lines.append(_render_segment(tag, e, comp))
            if tag == "BEG":
                po, po_date = g(e, 3), _x12_date(g(e, 5))
                fields.update(po_number=po, po_date=po_date, po_purpose=BEG_PURPOSE.get(g(e, 1), g(e, 1)),
                              po_type=BEG_TYPE.get(g(e, 2), g(e, 2)))
            elif tag == "N1":
                names[N1_ROLES.get(g(e, 1), g(e, 1)).lower().replace(" ", "_")] = g(e, 2)
            elif tag == "PO1":
                ids = {g(e, i): g(e, i + 1) for i in range(6, len(e) - 1, 2) if g(e, i) or g(e, i + 1)}
                qty, price = _num(g(e, 2)), _num(g(e, 4))
                ext = round(qty * price, 2) if isinstance(qty, (int, float)) and isinstance(price, (int, float)) else None
                po_lines.append({"line": g(e, 1), "quantity": qty, "unit": g(e, 3), "unit_price": price,
                                 "extended_amount": ext, "price_basis": g(e, 5) or None,
                                 "product_ids": ", ".join(f"{k}:{v}" for k, v in ids.items()) or None, "segment": idx})
            elif tag == "SE":
                n_said = _num(g(e, 1))
                if isinstance(n_said, int) and n_said != len(cur["segs"]):
                    out.notes.append(f"SE of transaction {cur['control']} says {n_said} segments, found {len(cur['segs'])}")
        fields.update({f"{k}_name": v for k, v in names.items()})
        fields["line_count"] = len(po_lines)
        tot = [x["extended_amount"] for x in po_lines if x["extended_amount"] is not None]
        if tot:
            fields["total_amount"] = round(sum(tot), 2)
            text_lines.append(f"Order total: {sum(tot):,.2f}")
        if lines_t is not None:
            for x in po_lines:
                lines_t.add([po, po_date, cur["control"], x["line"], x["quantity"], x["unit"], x["unit_price"],
                             x["extended_amount"], x["price_basis"], x["product_ids"], names.get("buyer")],
                            f"segment {x['segment']}")
        a, b = cur["segs"][0][0], cur["segs"][-1][0]
        tags = ["edi", f"x12-{cur['type']}"] if cur["type"] else ["edi"]
        return Block("transaction", "\n".join(text_lines), f"segments {a}-{b}", fields=fields, tags=tags)


# =============================================================================== HL7 v2

HL7_EVENTS = {"A01": "admit", "A02": "transfer", "A03": "discharge", "A04": "register outpatient",
              "A05": "pre-admit", "A06": "outpatient to inpatient", "A07": "inpatient to outpatient",
              "A08": "update patient information", "A11": "cancel admit", "A12": "cancel transfer",
              "A13": "cancel discharge", "A28": "add person", "A31": "update person", "A40": "merge patient"}
CANCEL_EVENTS = {"A11", "A12", "A13", "A27", "A29", "A32", "A33", "A38"}
CANCELS = {"A11": "A01", "A12": "A02", "A13": "A03", "A38": "A05"}


def _hl7_time(s: str) -> str | None:
    """HL7 TS: YYYY[MM[DD[HHMM[SS[.S]]]]][+/-ZZZZ] -> ISO (local time, as sent)."""
    m = re.match(r"^(\d{4})(\d\d)?(\d\d)?(\d\d)?(\d\d)?(\d\d)?(\.\d+)?([+-]\d{4})?$", s.strip())
    if not m:
        return s or None
    y, mo, d, h, mi, se, frac, tz = m.groups()
    out = y + (f"-{mo}" if mo else "") + (f"-{d}" if d else "")
    if h:
        out += f"T{h}:{mi or '00'}:{se or '00'}{frac or ''}"
        if tz:
            out += f"{tz[:3]}:{tz[3:]}"
    return out


def hl7_messages(data: bytes) -> tuple[list[str], bool]:
    """Split a stream into message texts. Returns (messages, was MLLP framed)."""
    text = data.decode("latin-1")
    if "\x0b" in text[:64] or "\x1c" in text:
        parts = re.findall(r"\x0b(.*?)\x1c\r?", text, re.S)
        if parts:
            return parts, True
    # no framing: a message starts at each MSH segment
    text = text.replace("\r\n", "\r").replace("\n", "\r")
    chunks = re.split(r"\r(?=MSH\|)", text)
    return [c for c in chunks if c.strip()], False


class _Seg:
    def __init__(self, line: str, fsep: str):
        self.name = line[:3]
        self.parts = line.split(fsep)
        self.is_msh = self.name == "MSH"

    def f(self, n: int) -> str:
        """Field n as numbered by the standard (MSH-1 is the separator itself)."""
        i = n - 1 if self.is_msh else n
        if self.is_msh and n == 1:
            return "|"
        return self.parts[i] if 0 <= i < len(self.parts) else ""


def _comp(v: str, i: int, sep: str = "^") -> str:
    p = v.split(sep)
    return p[i - 1] if i - 1 < len(p) else ""


@reader
class Hl7Reader(Reader):
    name = "hl7_v2"
    version = 1
    types = ("hl7",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        msgs, framed = hl7_messages(data)
        if not msgs:
            raise ReadError("hl7: no messages")
        out = Parsed()
        if framed:
            out.notes.append("MLLP framing (0x0B ... 0x1C 0x0D) stripped")
        seen_ctrl: dict = {}
        by_visit: dict = {}
        t = Table("messages", ["message", "control_id", "message_type", "event", "event_name", "message_time",
                               "patient_id", "patient_name", "birth_date", "visit_number", "location",
                               "patient_class", "discharge_time", "resend_of", "is_cancel"])
        counts = {"messages": 0, "resends": 0, "cancels": 0}
        events: dict = {}
        for n, raw in enumerate(msgs, 1):
            raw_text, _e, _nn = decode(raw.encode("latin-1"))
            segs_txt = [s for s in re.split(r"\r\n|\r|\n", raw_text) if s.strip()]
            if not segs_txt or not segs_txt[0].startswith("MSH"):
                out.notes.append(f"message {n} does not start with MSH; skipped")
                continue
            fsep = segs_txt[0][3]
            enc = segs_txt[0][4:8]
            csep = enc[0] if enc else "^"
            segs = [_Seg(s, fsep) for s in segs_txt]
            first = {}
            for s in segs:
                first.setdefault(s.name, s)
            msh = first["MSH"]
            ctrl = msh.f(10)
            mtype = msh.f(9)
            mcode, trig = _comp(mtype, 1, csep), _comp(mtype, 2, csep)
            evn = first.get("EVN")
            if not trig and evn:
                trig = evn.f(1)
            fields = {"control_id": ctrl, "message_type": mtype.replace(csep, "^"), "event": trig,
                      "event_name": HL7_EVENTS.get(trig), "message_time": _hl7_time(msh.f(7)),
                      "sending_app": _comp(msh.f(3), 1, csep), "sending_facility": _comp(msh.f(4), 1, csep),
                      "receiving_app": _comp(msh.f(5), 1, csep), "receiving_facility": _comp(msh.f(6), 1, csep),
                      "processing_id": msh.f(11), "version": msh.f(12)}
            if evn:
                fields["event_recorded"] = _hl7_time(evn.f(2))
            pid = first.get("PID")
            if pid:
                pid3 = pid.f(3).split(enc[1] if len(enc) > 1 else "~")[0]
                fields["patient_id"] = _comp(pid3, 1, csep)
                fields["patient_id_authority"] = " ".join(x for x in (_comp(pid3, 4, csep), _comp(pid3, 5, csep)) if x)
                nm = pid.f(5)
                fields["patient_name"] = ", ".join(x for x in (_comp(nm, 1, csep), _comp(nm, 2, csep)) if x)
                fields["birth_date"] = _hl7_time(pid.f(7))
                fields["sex"] = pid.f(8)
            pv1 = first.get("PV1")
            if pv1:
                loc = pv1.f(3)
                fields["patient_class"] = pv1.f(2)
                fields["location"] = " ".join(x for x in loc.split(csep) if x)
                fields["hospital_service"] = pv1.f(10)
                fields["visit_number"] = _comp(pv1.f(19), 1, csep)
                fields["admit_time"] = _hl7_time(pv1.f(44)) if pv1.f(44) else None
                fields["discharge_time"] = _hl7_time(pv1.f(45)) if pv1.f(45) else None
            tags = ["hl7", f"hl7-{trig}"] if trig else ["hl7"]
            counts["messages"] += 1
            events[trig] = events.get(trig, 0) + 1
            if ctrl and ctrl in seen_ctrl:
                tags.append("resend")
                fields["resend_of"] = seen_ctrl[ctrl]
                counts["resends"] += 1
            elif ctrl:
                seen_ctrl[ctrl] = f"message {n}"
            if trig in CANCEL_EVENTS:
                tags.append("cancel")
                counts["cancels"] += 1
                orig = by_visit.get((fields.get("visit_number"), CANCELS.get(trig)))
                if orig:
                    fields["cancels_message"] = orig
            elif fields.get("visit_number") and "resend" not in tags:
                by_visit.setdefault((fields["visit_number"], trig), f"message {n}")
            head = (f"HL7 {fields['message_type']} ({fields['event_name'] or trig or 'event'}), control id {ctrl}, "
                    f"sent {fields['message_time']} from {fields['sending_app']}/{fields['sending_facility']} "
                    f"to {fields['receiving_app']}/{fields['receiving_facility']}")
            if "resend" in tags:
                head += f"\nRESEND: same control id as {fields['resend_of']}"
            if "cancel" in tags:
                head += f"\nCANCEL: {fields['event_name'] or trig}" + (
                    f" of {fields['cancels_message']}" if fields.get("cancels_message") else "")
            body = kv_text({k: fields.get(k) for k in ("patient_id", "patient_name", "birth_date", "sex", "visit_number",
                                                        "patient_class", "location", "hospital_service", "admit_time",
                                                        "discharge_time", "event_recorded")})
            text = head + ("\n" + body if body else "") + "\nSegments:\n" + "\n".join(s.rstrip(fsep) for s in segs_txt)
            out.blocks.append(Block("message", text, f"message {n}", fields=fields, tags=tags))
            t.add([n, ctrl, mcode, trig, fields["event_name"], fields["message_time"], fields.get("patient_id"),
                   fields.get("patient_name"), fields.get("birth_date"), fields.get("visit_number"), fields.get("location"),
                   fields.get("patient_class"), fields.get("discharge_time"), fields.get("resend_of"),
                   "cancel" in tags], f"message {n}")
        if not out.blocks:
            raise ReadError("hl7: no readable messages")
        if counts["resends"]:
            out.notes.append(f"{counts['resends']} messages reuse an earlier MSH-10 control id (resends)")
        out.tables.append(t)
        summ = (f"HL7 v2 stream {path.rsplit('/', 1)[-1]}: {counts['messages']} messages, "
                f"{len(seen_ctrl)} distinct control ids, {counts['resends']} resends (same MSH-10), "
                f"{counts['cancels']} cancel messages.\nEvents: " + ", ".join(
                    f"{k} {HL7_EVENTS.get(k, '')} {v}".replace("  ", " ") for k, v in sorted(events.items(), key=str)))
        out.blocks.insert(0, Block("table_summary", summ, "file", fields=dict(counts, events=events),
                                   tags=["hl7"] + (["mllp"] if framed else [])))
        return out
