"""Generic XML, with a few shapes made easier to read.

lxml parses first in strict mode; if that fails it parses again with
recover=True and says so in the notes. Entities are never resolved and no
DTD is loaded (no XXE). Namespace prefixes are stripped from tags and
attribute names for readability ("md:Partner" -> "Partner").

Attribute values are text like any other: SMS Backup & Restore keeps the
message body in <sms body="...">, Windows event logs keep fields in
<Data Name="...">value</Data>.

Records: when one parent holds >= 3 children with the same tag (and they are
at least half its children), that element path is a record path. Each
record path becomes a Table (columns = attributes + child paths, flattened;
`lines` = "line N", the element's source line) and each record a "record"
block. A record path nested in another (TallyFlow invoice inside account)
gets its own table; its rows carry the outer record's plain values as
"account.ref", "account.name", ... Repeated <X Name="k">v</X> children
(Windows EventData) become columns "X.k" instead of records.

Everything outside records becomes element-path text lines ("Body/Job/Name:
Jones County"), cut into "element" blocks by source line.

Shapes: SOAP envelopes (block "soap_message" with the payload flattened in
fields), SMS Backup & Restore (direction and UTC time columns, a readable
line per message), Windows event export (EventID / time / user up front).
Surrogate-pair character references (&#55357;&#56397;, written by Android
backup apps) are joined into one character before parsing."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone

from lxml import etree

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, kv_text, reader
from harness.parse.textcodec import decode

MIN_RECORDS = 3
NAME_ATTRS = ("Name", "name", "key", "Key")

_SURR = re.compile(rb"&#(x[0-9a-fA-F]+|\d+);(?:&#(x[0-9a-fA-F]+|\d+);)?")


def _num(ref: bytes) -> int:
    s = ref.decode()
    return int(s[1:], 16) if s[0] in "xX" else int(s)


def fix_char_refs(data: bytes) -> tuple[bytes, int]:
    """Join UTF-16 surrogate pairs written as two numeric references; turn lone
    surrogates and other references XML forbids into U+FFFD."""
    fixed = 0

    def sub(m):
        nonlocal fixed
        a = _num(m.group(1))
        b = _num(m.group(2)) if m.group(2) else None
        if 0xD800 <= a <= 0xDBFF and b is not None and 0xDC00 <= b <= 0xDFFF:
            fixed += 1
            return f"&#{0x10000 + ((a - 0xD800) << 10) + (b - 0xDC00)};".encode()
        bad = lambda n: 0xD800 <= n <= 0xDFFF or n > 0x10FFFF or (n < 0x20 and n not in (9, 10, 13))  # noqa: E731
        if bad(a) or (b is not None and bad(b)):
            fixed += 1
            first = b"&#65533;" if bad(a) else m.group(0)[:m.group(0).index(b";") + 1]
            second = b"" if b is None else (b"&#65533;" if bad(b) else f"&#{b};".encode())
            return first + second
        return m.group(0)

    if b"&#" not in data:
        return data, 0
    return _SURR.sub(sub, data), fixed


def attr_value(v: str) -> str:
    """Attribute values are kept as written, except long base64 blobs."""
    if len(v) >= 1000 and _B64.fullmatch(v):
        return f"[base64 data, {len(v)} characters]"
    return v


def local(name) -> str:
    if not isinstance(name, str):
        return ""
    return etree.QName(name).localname if name.startswith("{") else name.split(":")[-1]


_B64 = re.compile(r"[A-Za-z0-9+/=\s]{1000,}")


def clean(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) >= 1000 and _B64.fullmatch(s):
        return f"[base64 data, {len(s)} characters]"
    return s


def parse_xml(data: bytes) -> tuple[etree._Element, list[str]]:
    notes: list[str] = []
    data, n = fix_char_refs(data)
    if n:
        notes.append(f"repaired {n} invalid character references (UTF-16 surrogate pairs)")
    kw = dict(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True, remove_comments=False)
    try:
        return etree.fromstring(data, etree.XMLParser(**kw)), notes
    except etree.XMLSyntaxError as e:
        first = str(e)
    except ValueError as e:        # e.g. unicode with encoding declaration
        first = str(e)
    p = etree.XMLParser(recover=True, **kw)
    root = None
    try:
        root = etree.fromstring(data, p)
    except (etree.XMLSyntaxError, ValueError):
        root = None
    if root is None:
        # wrong encoding declaration: decode ourselves and drop the declaration
        text, enc, dn = decode(data)
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text.lstrip("﻿"))
        try:
            root = etree.fromstring(text.encode("utf-8"), etree.XMLParser(recover=True, encoding="utf-8", **kw))
        except (etree.XMLSyntaxError, ValueError):
            root = None
        notes += dn
    if root is None:
        raise ReadError(f"xml: not parseable even in recovery mode ({first})")
    errs = len(p.error_log) if p.error_log else 0
    notes.append(f"xml is not well-formed ({first}); parsed in recovery mode"
                 + (f", {errs} errors" if errs else "") + " - some content may be missing")
    return root, notes


def elements(el):
    return [c for c in el if isinstance(c.tag, str)]


def tag_path(el, root) -> str:
    parts = []
    while el is not None:
        parts.append(local(el.tag))
        if el is root:
            break
        el = el.getparent()
    return "/".join(reversed(parts))


def name_value_group(group: list) -> bool:
    """<Data Name="a">x</Data><Data Name="b">y</Data>...: a key/value list."""
    for attr in NAME_ATTRS:
        keys = [g.get(attr) for g in group]
        if all(keys) and len(set(keys)) == len(keys) and not any(elements(g) for g in group) \
                and all(len(g.attrib) == 1 for g in group):
            return True
    return False


def name_attr(el) -> str | None:
    for attr in NAME_ATTRS:
        if el.get(attr):
            return el.get(attr)
    return None


def find_record_paths(root) -> dict[str, int]:
    """Element path -> number of records with that path."""
    cand: dict[str, int] = defaultdict(int)
    ok: set[str] = set()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        kids = elements(el)
        if len(kids) < MIN_RECORDS:
            continue
        groups: dict[str, list] = defaultdict(list)
        for k in kids:
            groups[local(k.tag)].append(k)
        for tag, g in groups.items():
            if len(g) >= MIN_RECORDS and len(g) * 2 >= len(kids) and not name_value_group(g):
                ok.add(tag_path(g[0], root))
    for el in root.iter():
        if isinstance(el.tag, str):
            p = tag_path(el, root)
            if p in ok:
                cand[p] += 1
    return dict(cand)


def flatten_el(el, root, record_paths: set, prefix: str = "", out: dict | None = None) -> dict:
    """Attributes and children of `el` as {column: text}. Child record paths are skipped."""
    out = {} if out is None else out
    for k, v in el.attrib.items():
        key = local(k)
        if key.startswith("xmlns"):
            continue
        col = f"{prefix}.{key}" if prefix else key
        if not prefix and any(local(c.tag) == key for c in elements(el)):
            col = f"@{key}"
        out[col] = attr_value(v)
    txt = clean(el.text)
    kids = elements(el)
    if txt:
        out[prefix or "text"] = txt
    groups: dict[str, list] = defaultdict(list)
    for c in kids:
        groups[local(c.tag)].append(c)
    for tag, g in groups.items():
        if tag_path(g[0], root) in record_paths:
            continue
        base = f"{prefix}.{tag}" if prefix else tag
        if len(g) > 1 and name_value_group(g):
            for c in g:
                out[f"{prefix}.{name_attr(c)}" if prefix else name_attr(c)] = clean(c.text)
            continue
        for i, c in enumerate(g, 1):
            p = base if len(g) == 1 else f"{base}[{i}]"
            if not elements(c) and not c.attrib:
                v = clean(c.text)
                if v:
                    out[p] = v
            elif not elements(c) and clean(c.text) and c.attrib:
                out[p] = clean(c.text)
                for k, v in c.attrib.items():
                    if not local(k).startswith("xmlns"):
                        out[f"{p}.{local(k)}"] = attr_value(v)
            else:
                flatten_el(c, root, record_paths, p, out)
    for c in kids:      # text after child elements (mixed content)
        if clean(c.tail):
            out[f"{prefix}.tail" if prefix else "tail"] = (out.get(f"{prefix}.tail" if prefix else "tail", "") + " "
                                                          + clean(c.tail)).strip()
    return out


def leaf_lines(el, root, record_paths: set, out: list, skip_root=True):
    """(sourceline, "path: value") for everything outside records."""
    p = tag_path(el, root)
    if p in record_paths and el is not root:
        return
    show = "/".join(p.split("/")[1:]) if skip_root else p
    show = show or local(root.tag)
    for k, v in el.attrib.items():
        if not local(k).startswith("xmlns"):
            out.append((el.sourceline or 0, f"{show}/@{local(k)}: {attr_value(v)}"))
    t = clean(el.text)
    if t:
        out.append((el.sourceline or 0, f"{show}: {t}"))
    for c in el:
        if isinstance(c.tag, str):
            leaf_lines(c, root, record_paths, out, skip_root)
            if clean(c.tail):
                out.append((c.sourceline or 0, f"{show}: {clean(c.tail)}"))
        elif isinstance(c, etree._Comment):
            continue


def epoch_ms(v) -> str | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if n > 10 ** 11:
        n /= 1000
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


WIN_KEYS = ("System.EventID", "System.TimeCreated.SystemTime", "System.Computer")
SMS_TYPE = {"1": "received", "2": "sent", "3": "draft", "4": "outbox", "5": "failed", "6": "queued"}
MMS_BOX = {"1": "received", "2": "sent", "3": "draft", "4": "outbox"}


def is_null(v) -> bool:
    return v is None or v == "" or v == "null"


@reader
class XmlReader(Reader):
    name = "xml"
    version = 1
    types = ("xml",)
    family = "markup"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        root, notes = parse_xml(data)
        out = Parsed(notes=notes)
        rootname = local(root.tag)
        shape = self._shape(root)
        record_paths = find_record_paths(root)
        rp = set(record_paths)
        if shape == "sms":
            rp |= {tag_path(e, root) for e in elements(root) if local(e.tag) in ("sms", "mms")}
        if shape == "windows_events":
            out.notes.append("Windows event export: one row per <Event>")

        # comments (top level and anywhere)
        com = [c for c in root.iter(etree.Comment)]
        prev = root.getprevious()
        while prev is not None:
            if isinstance(prev, etree._Comment):
                com.insert(0, prev)
            prev = prev.getprevious()
        for i, c in enumerate(com, 1):
            t = clean(c.text)
            if re.search(r"[A-Za-z]{3}", t):
                out.blocks.append(Block("comment", t, f"line {c.sourceline}" if c.sourceline else f"comment {i}",
                                        tags=["xml-comment"]))

        if shape == "soap":
            self._soap(root, out)

        # record tables, outermost first
        first_line: dict[str, int] = {}
        for e in root.iter():
            if isinstance(e.tag, str):
                first_line.setdefault(tag_path(e, root), e.sourceline or 0)
        by_depth = sorted(rp, key=lambda p: (p.count("/"), first_line.get(p, 0), p))
        for p in by_depth:
            els = [e for e in root.iter() if isinstance(e.tag, str) and tag_path(e, root) == p]
            outer = [q for q in by_depth if p.startswith(q + "/")]
            recs, lines = [], []
            for e in els:
                rec: dict = {}
                for q in outer:               # context from the enclosing records
                    anc = e.getparent()
                    while anc is not None and tag_path(anc, root) != q:
                        anc = anc.getparent()
                    if anc is not None:
                        qn = q.rsplit("/", 1)[-1]
                        for k, v in flatten_el(anc, root, rp).items():
                            rec[f"{qn}.{k}"] = v
                rec.update(flatten_el(e, root, rp))
                if shape == "sms":
                    self._sms_extra(e, rec)
                recs.append(rec)
                lines.append(f"line {e.sourceline}" if e.sourceline else "")
            tname = p.rsplit("/", 1)[-1]
            cols: list[str] = []
            seen = set()
            for r in recs:
                for k in r:
                    if k not in seen:
                        seen.add(k)
                        cols.append(k)
            if shape == "sms":
                front = [c for c in ("direction", "date_utc", "contact_name", "address", "body") if c in seen]
                cols = front + [c for c in cols if c not in front]
            if shape == "windows_events":
                front = [c for c in WIN_KEYS if c in seen]
                cols = front + [c for c in cols if c not in front]
            same = [x for x in rp if x.rsplit("/", 1)[-1] == tname]
            t = Table(tname if len(same) <= 1 else p, cols)
            for r, ln in zip(recs, lines):
                t.add([r.get(c) for c in cols], ln)
            out.tables.append(t)
            for n, (e, r, ln) in enumerate(zip(els, recs, lines), 1):
                out.blocks.append(Block("record", self._record_text(shape, tname, n, r),
                                        f"{tname} {n}" + (f" ({ln})" if ln else ""), fields=r,
                                        tags=[shape] if shape != "generic" else []))
            if shape != "generic":
                t.tags.append(shape)
            if shape == "sms" and tname == "mms":
                self._mms_parts(els, path, ctx, out)

        # everything else as element-path lines
        leftovers: list[tuple[int, str]] = []
        leaf_lines(root, root, rp, leftovers)
        if shape == "soap":
            leftovers = [x for x in leftovers if not x[1].startswith(("Body/", "Header/", "Body:", "Header:"))]
        if leftovers:
            out.blocks.extend(self._element_blocks(leftovers, shape))
        if not out.blocks and not out.tables:
            out.notes.append(f"xml document <{rootname}> holds no text or attribute values")
        return out

    # ---- shapes -----------------------------------------------------------------

    def _shape(self, root) -> str:
        n = local(root.tag)
        if n == "Envelope" and "soap" in (root.tag or "").lower() or n == "Envelope" and \
                any(local(c.tag) == "Body" for c in elements(root)):
            return "soap"
        if n == "smses" or (n == "allsms") or (elements(root) and all(local(c.tag) in ("sms", "mms") for c in elements(root))):
            return "sms"
        if n == "Events" and elements(root) and local(elements(root)[0].tag) == "Event":
            return "windows_events"
        return "generic"

    def _soap(self, root, out: Parsed):
        body = next((c for c in elements(root) if local(c.tag) == "Body"), None)
        header = next((c for c in elements(root) if local(c.tag) == "Header"), None)
        if body is None:
            return
        for payload in elements(body):
            action = local(payload.tag)
            f = flatten_el(payload, root, set())
            fault = action == "Fault"
            text = [f"SOAP {'fault' if fault else 'message'} {action}"]
            if header is not None:
                hf = flatten_el(header, root, set())
                if hf:
                    text.append("Header: " + "; ".join(f"{k}: {v}" for k, v in hf.items()))
            text.append(kv_text(f))
            out.blocks.append(Block("soap_message", "\n".join(text), f"line {payload.sourceline}",
                                    fields={"soap_action": action, **f}, tags=["soap"] + (["soap-fault"] if fault else [])))

    def _sms_extra(self, e, rec: dict):
        tag = local(e.tag)
        if tag == "sms":
            rec["direction"] = SMS_TYPE.get(rec.get("type", ""), rec.get("type"))
        elif tag == "mms":
            rec["direction"] = MMS_BOX.get(rec.get("msg_box", ""), rec.get("msg_box"))
        u = epoch_ms(rec.get("date"))
        if u:
            rec["date_utc"] = u

    def _mms_parts(self, els, path, ctx, out: Parsed):
        """MMS attachments are base64 in <part data="...">: route them as files."""
        import base64
        import binascii
        for n, e in enumerate(els, 1):
            for part in e.iter():
                if not isinstance(part.tag, str) or local(part.tag) != "part" or is_null(part.get("data")):
                    continue
                name = part.get("cl") or part.get("name") or f"part{part.get('seq', '')}"
                try:
                    raw = base64.b64decode(part.get("data"), validate=False)
                except (binascii.Error, ValueError):
                    out.notes.append(f"mms {n}: part {name} has data that is not base64")
                    continue
                if ctx is None or ctx.route is None:
                    out.notes.append(f"mms {n}: attachment {name} ({len(raw)} bytes) not read (no router)")
                    continue
                res, _kind, _r = ctx.route(raw, f"{path}::mms {n}/{name}")
                out.extend(res, prefix=f"mms {n}/{name}: ")

    def _record_text(self, shape: str, tname: str, n: int, r: dict) -> str:
        if shape == "sms" and tname in ("sms", "mms"):
            who = r.get("contact_name")
            who = who if not is_null(who) and who != "(Unknown)" else ""
            addr = r.get("address", "")
            way = r.get("direction") or ""
            to = "from" if way == "received" else "to"
            when = r.get("readable_date") or r.get("date_utc") or ""
            body = r.get("body")
            if is_null(body):
                body = " ".join(v for k, v in r.items() if k.endswith(".text") and not is_null(v))
            head = f"{tname.upper()} {way} {when} {to} {who} ({addr})".replace("  ", " ")
            return f"{head}: {body}"
        if shape == "windows_events":
            head = "Event " + " ".join(str(r[k]) for k in WIN_KEYS if r.get(k))
            rest = {k: v for k, v in r.items() if k.startswith(("EventData.", "UserData."))}
            other = {k.removeprefix("System."): v for k, v in r.items() if k not in rest and k not in WIN_KEYS}
            return head + "\n" + kv_text({k.split(".", 1)[1]: v for k, v in rest.items()}) + \
                ("\n" + kv_text(other) if other else "")
        return f"{tname} {n}\n{kv_text(r)}"

    def _element_blocks(self, items: list[tuple[int, str]], shape: str) -> list[Block]:
        out: list[Block] = []
        size = 60
        for i in range(0, len(items), size):
            chunk = items[i:i + size]
            a = min(x[0] for x in chunk)
            b = max(x[0] for x in chunk)
            loc = f"line {a}" if a == b else f"lines {a}-{b}"
            out.append(Block("element", "\n".join(x[1] for x in chunk), loc,
                             tags=[shape] if shape != "generic" else []))
        return out


__all__ = ["XmlReader", "parse_xml", "fix_char_refs"]
