"""E-mail: mbox archives and single .eml files.

mbox: split on "From " separator lines (start of file or after a blank line,
followed by a header line), CRLF line ends normalised, ">From " unescaped
(mboxo and mboxrd both: one ">" is removed). Each message is parsed with
the stdlib email package, policy.default; a message it cannot handle is
parsed again with compat32.

One block per message, kind "message": text = the header lines (From, To,
Cc, Date, Subject) + the body; fields hold from/to/cc/date/date_iso/subject/
message_id/in_reply_to/references. Locator "message N" (mbox) or "message"
(eml).

Body: the text/plain part(s) are the body. When a text/html alternative
holds text that is not in the plain part (a hidden sentence, a note only in
the HTML), that text goes into a second block, kind "message_html", tagged
"html-only-text" (and "hidden-text" when CSS hides it). A message with only
HTML gets its body from the HTML (tag html-body). Text is data: an
instruction inside a message is kept as written and never followed.

Charsets: the declared charset is used when the bytes fit it (latin-1 and
ascii are read as cp1252, as mail clients do); a label that does not fit
falls back to the shared decoder (utf-8, else cp1252 line by line) and the
block is tagged "charset-mislabeled". RFC 2047 headers are decoded.

Attachments (and attached messages) go back through the router as
"<path>::message N/<filename>"; their blocks are merged with the prefix
"message N/<filename>: "."""
from __future__ import annotations

import email
import re
from email import policy
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, reader
from harness.parse.readers.html import Unit, html_units, unit_text
from harness.parse.textcodec import decode

HEADER_FIELDS = [("from", "From"), ("to", "To"), ("cc", "Cc"), ("bcc", "Bcc"), ("reply_to", "Reply-To"),
                 ("date", "Date"), ("subject", "Subject"), ("message_id", "Message-ID"),
                 ("in_reply_to", "In-Reply-To"), ("references", "References")]
SHOWN = ("From", "To", "Cc", "Date", "Subject")
_HDR_LINE = re.compile(rb"^[!-9;-~]+:")          # RFC 5322 field name then colon
_FROM_ESC = re.compile(rb"^>(>*From )", re.M)
_TOKENS = re.compile(r"\w+")


# ---- splitting --------------------------------------------------------------

def split_mbox(data: bytes) -> list[tuple[bytes, bytes, int]]:
    """[(envelope line, message bytes, 1-based line of the From_ line)]."""
    data = data.replace(b"\r\n", b"\n")
    lines = data.split(b"\n")
    starts: list[int] = []
    for i, ln in enumerate(lines):
        if not ln.startswith(b"From "):
            continue
        if i > 0 and lines[i - 1].strip():
            continue
        nxt = next((x for x in lines[i + 1:i + 4] if x.strip()), b"")
        if _HDR_LINE.match(nxt) or i == 0:
            starts.append(i)
    out = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(lines)
        body = lines[s + 1:e]
        while body and not body[-1].strip():
            body.pop()
        raw = b"\n".join(body) + b"\n"
        raw = _FROM_ESC.sub(rb"\1", raw)
        out.append((lines[s], raw, s + 1))
    return out


# ---- decoding helpers -----------------------------------------------------------

def header_str(msg: Message, name: str) -> str:
    try:
        vals = msg.get_all(name)
    except Exception:
        vals = None
    if not vals:
        return ""
    out = []
    for v in vals:
        try:
            s = str(v)
        except Exception:
            s = v if isinstance(v, str) else repr(v)
        if "=?" in s:
            try:
                s = str(make_header(decode_header(s)))
            except Exception:
                pass
        out.append(re.sub(r"\s*\n\s*", " ", s).strip())
    return ", ".join(x for x in out if x)


def decode_part_text(part: Message) -> tuple[str, list[str]]:
    """Text of a text/* part and tags (charset-mislabeled ...)."""
    tags: list[str] = []
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    if payload is None:
        p = part.get_payload()
        return (p if isinstance(p, str) else ""), tags
    cs = (part.get_content_charset() or "").lower().strip()
    if cs in ("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii", "iso_8859-1", ""):
        cs = "cp1252" if cs else ""
    text = None
    if cs:
        try:
            text = payload.decode(cs)
        except (LookupError, UnicodeDecodeError):
            tags.append("charset-mislabeled")
    if text is None:
        text, _enc, _n = decode(payload)
        return text, tags
    fixed, _enc, notes = decode(text.encode("utf-8"))      # mojibake repair + NFC
    if any("double-encoded" in n for n in notes):
        tags.append("mojibake-repaired")
    return fixed, tags


def norm_tokens(s: str) -> list[str]:
    return [t.lower() for t in _TOKENS.findall(s)]


def html_only_units(units: list[Unit], plain: str) -> list[Unit]:
    """HTML units whose words are mostly missing from the plain text."""
    have = set(norm_tokens(plain))
    out = []
    for u in units:
        if u.kind == "table":     # judge a table by its cells, not its column names
            toks = norm_tokens(" ".join(" ".join(r) for r in (u.rows[1:] if u.header else u.rows)))
        else:
            toks = norm_tokens(unit_text(u))
        if not toks:
            continue
        missing = sum(1 for t in toks if t not in have)
        if u.hidden or missing / len(toks) > 0.1:
            out.append(u)
    return out


def iso_date(s: str) -> str | None:
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        return None
    return d.isoformat() if d else None


# ---- one message -----------------------------------------------------------------

def parse_message(raw: bytes) -> tuple[Message, list[str]]:
    notes: list[str] = []
    try:
        msg = email.message_from_bytes(raw, policy=policy.default)
        # touch what we read later so a broken header fails here, not halfway
        for _k, h in HEADER_FIELDS:
            header_str(msg, h)
        list(msg.walk())
        return msg, notes
    except Exception as e:
        notes.append(f"message parsed with compat32 after {type(e).__name__}: {e}")
    return email.message_from_bytes(raw, policy=policy.compat32), notes


def _filename(part: Message, n: int) -> str:
    try:
        fn = part.get_filename()
    except Exception:
        fn = None
    if fn and "=?" in fn:
        try:
            fn = str(make_header(decode_header(fn)))
        except Exception:
            pass
    if fn:
        return re.sub(r"[\\/\x00-\x1f]", "_", fn).strip() or f"part{n}"
    ct = part.get_content_type()
    ext = {"text/plain": "txt", "text/html": "html", "text/csv": "csv", "message/rfc822": "eml",
           "application/pdf": "pdf", "text/calendar": "ics"}.get(ct, "bin")
    return f"part{n}.{ext}"


def walk_parts(msg: Message):
    """Yields (kind, part): kind is plain, html or attachment. message/rfc822
    parts are yielded whole as attachments, never walked into."""
    def rec(p: Message, in_alt: bool):
        ct = p.get_content_type()
        if ct == "message/rfc822":
            yield "attachment", p
            return
        if p.is_multipart():
            for sub in p.get_payload() or []:
                if isinstance(sub, Message):
                    yield from rec(sub, in_alt or ct == "multipart/alternative")
            return
        try:
            disp = p.get_content_disposition()
        except Exception:
            disp = None
        try:
            fn = p.get_filename()
        except Exception:
            fn = None
        if disp == "attachment" or (fn and ct not in ("text/plain", "text/html")) or \
                (fn and disp != "inline" and ct in ("text/plain", "text/html") and p is not msg):
            yield "attachment", p
        elif ct == "text/plain":
            yield "plain", p
        elif ct == "text/html":
            yield "html", p
        elif ct.startswith("text/") and ct not in ("text/calendar", "text/csv", "text/x-vcard", "text/vcard"):
            yield "plain", p
        else:
            yield "attachment", p
    yield from rec(msg, False)


def read_message(raw: bytes, n: int | None, path: str, ctx, out: Parsed, envelope: str = "") -> None:
    msg, notes = parse_message(raw)
    loc = f"message {n}" if n is not None else "message"
    out.notes += [f"{loc}: {x}" for x in notes]
    fields: dict = {}
    for key, h in HEADER_FIELDS:
        v = header_str(msg, h)
        if v:
            fields[key] = v
    if fields.get("date"):
        iso = iso_date(fields["date"])
        if iso:
            fields["date_iso"] = iso
    if envelope:
        fields["envelope"] = envelope
    for key in ("from", "to", "cc"):
        if fields.get(key):
            fields[f"{key}_addresses"] = [a.lower() for _nm, a in getaddresses([fields[key]]) if a]
    tags: list[str] = []
    plain, htmls, attachments = [], [], []
    for kind, part in walk_parts(msg):
        if kind == "plain":
            t, tg = decode_part_text(part)
            plain.append(t)
            tags += tg
        elif kind == "html":
            t, tg = decode_part_text(part)
            htmls.append(t)
            tags += tg
        else:
            attachments.append(part)
    body = "\n\n".join(x.strip("\n") for x in plain if x.strip())
    html_blocks: list[Block] = []
    if htmls:
        units: list[Unit] = []
        for h in htmls:
            try:
                units += html_units(h)[0]
            except Exception as e:
                out.notes.append(f"{loc}: html part not readable ({type(e).__name__})")
        if not body:
            vis = [u for u in units if not u.hidden]
            body = "\n".join(unit_text(u) for u in vis)
            tags.append("html-body")
            extra = [u for u in units if u.hidden]
        else:
            extra = html_only_units(units, body)
        if extra:
            text = "\n".join(unit_text(u) for u in extra)
            htags = ["html-only-text"] if plain else []
            if any(u.hidden for u in extra):
                htags.append("hidden-text")
                out.notes.append(f"{loc}: html part holds text hidden with CSS (tag hidden-text)")
            hf = {k: fields[k] for k in ("from", "date", "subject") if k in fields}
            hidden_by = sorted({u.why for u in extra if u.hidden and u.why})
            if hidden_by:
                hf["hidden_by"] = hidden_by
            html_blocks.append(Block("message_html", text, f"{loc}, html part", fields=hf, tags=htags))
    head = "\n".join(f"{h}: {fields[k]}" for k, h in HEADER_FIELDS if h in SHOWN and fields.get(k))
    if attachments:
        fields["attachments"] = [_filename(p, i) for i, p in enumerate(attachments, 1)]
        head += "\nAttachments: " + ", ".join(fields["attachments"])
    subj = fields.get("subject", "")
    if re.match(r"(?i)\s*(auto(matic)? ?reply|out of (the )?office)", subj) or header_str(msg, "Auto-Submitted") not in ("", "no"):
        tags.append("auto-reply")
    if msg.defects:
        tags.append("mime-defects")
    out.blocks.append(Block("message", f"{head}\n\n{body}".strip(), loc, fields=fields, tags=sorted(set(tags))))
    out.blocks.extend(html_blocks)
    for i, part in enumerate(attachments, 1):
        name = fields["attachments"][i - 1]
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload()
            inner = inner[0] if isinstance(inner, list) and inner else inner
            try:
                data = inner.as_bytes() if isinstance(inner, Message) else bytes(str(inner), "utf-8")
            except Exception:
                data = bytes(part.get_payload(decode=False) or b"", "utf-8") if isinstance(part.get_payload(), str) else b""
        else:
            try:
                data = part.get_payload(decode=True) or b""
            except Exception:
                data = b""
        if not data:
            out.notes.append(f"{loc}: attachment {name} is empty")
            continue
        if ctx is None or getattr(ctx, "route", None) is None:
            out.notes.append(f"{loc}: attachment {name} ({len(data)} bytes) not read (no router)")
            continue
        res, _kind, _rname = ctx.route(data, f"{path}::{loc}/{name}")
        out.extend(res, prefix=f"{loc}/{name}: ")


@reader
class EmailReader(Reader):
    name = "email"
    version = 1
    types = ("mbox", "eml")
    family = "mail"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        out = Parsed()
        head = data.lstrip(b"\xef\xbb\xbf\r\n \t")[:5]
        if head == b"From ":
            msgs = split_mbox(data.lstrip(b"\xef\xbb\xbf\r\n \t"))
            if not msgs:
                raise ReadError("mbox: no messages found")
            for n, (env, raw, line) in enumerate(msgs, 1):
                try:
                    read_message(raw, n, path, ctx, out, envelope=env.decode("latin-1")[5:].strip())
                except Exception as e:      # one bad message must not lose the mailbox
                    out.notes.append(f"message {n} (line {line}): not readable ({type(e).__name__}: {e})")
            out.notes.insert(0, f"mbox with {len(msgs)} messages")
        else:
            raw = data.lstrip(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")
            read_message(raw, None, path, ctx, out)
        if not out.blocks:
            raise ReadError("email: no message could be read")
        return out
