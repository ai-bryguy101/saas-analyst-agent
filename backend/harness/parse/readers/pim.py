"""Personal information manager exports: iCalendar (.ics) and vCard (.vcf).

iCalendar: lines are unfolded (CRLF + space/tab), one block per VEVENT
(and VTODO) with start/end, TZID, RRULE in words, EXDATE, RECURRENCE-ID and
STATUS. Recurrences are not expanded. An override that cancels one
occurrence (RECURRENCE-ID + STATUS:CANCELLED) is tagged cancelled-override.
Windows zone names ("Eastern Standard Time") get their IANA name in tz_iana.

vCard 2.1 and 3.0/4.0: one block and one table row per card. 2.1
QUOTED-PRINTABLE values (soft line breaks, CHARSET=WINDOWS-1252) and 3.0
backslash escapes are decoded; the raw value is kept in "<prop>_raw"."""
from __future__ import annotations

import base64
import quopri
import re
from datetime import date, datetime, timedelta

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode


# ---- content lines (shared by both formats) ---------------------------------

def split_content_line(line: str) -> tuple[str, dict, str] | None:
    """'DTSTART;TZID="Eastern Standard Time":20220906T100000' ->
    ('DTSTART', {'TZID': 'Eastern Standard Time'}, '20220906T100000').
    Bare 2.1 params (TEL;WORK;VOICE) go to params['TYPE'] as a list."""
    i, inq = 0, False
    while i < len(line):
        c = line[i]
        if c == '"':
            inq = not inq
        elif c == ":" and not inq:
            break
        i += 1
    if i >= len(line):
        return None
    head, value = line[:i], line[i + 1:]
    parts = []
    cur, inq = "", False
    for c in head:
        if c == '"':
            inq = not inq
            continue
        if c == ";" and not inq:
            parts.append(cur)
            cur = ""
        else:
            cur += c
    parts.append(cur)
    name = parts[0].strip().upper()
    if "." in name:                     # vCard group prefix: item1.TEL
        name = name.split(".", 1)[1]
    params: dict = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            k = k.strip().upper()
            if k == "TYPE":
                params.setdefault("TYPE", []).extend(x.strip().upper() for x in v.split(",") if x.strip())
            else:
                params[k] = v
        elif p.strip():
            params.setdefault("TYPE", []).append(p.strip().upper())
    return name, params, value


def _unescape(v: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


# =============================================================================== iCalendar

WINDOWS_TZ = {
    "eastern standard time": "America/New_York", "us eastern standard time": "America/Indianapolis",
    "central standard time": "America/Chicago", "mountain standard time": "America/Denver",
    "us mountain standard time": "America/Phoenix", "pacific standard time": "America/Los_Angeles",
    "alaskan standard time": "America/Anchorage", "hawaiian standard time": "Pacific/Honolulu",
    "atlantic standard time": "America/Halifax", "newfoundland standard time": "America/St_Johns",
    "gmt standard time": "Europe/London", "greenwich standard time": "Atlantic/Reykjavik",
    "w. europe standard time": "Europe/Berlin", "romance standard time": "Europe/Paris",
    "central europe standard time": "Europe/Budapest", "india standard time": "Asia/Kolkata",
    "tokyo standard time": "Asia/Tokyo", "aus eastern standard time": "Australia/Sydney",
    "china standard time": "Asia/Shanghai", "utc": "Etc/UTC",
}
DAYS = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday", "SA": "Saturday",
        "SU": "Sunday"}
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def ics_time(value: str, params: dict) -> tuple[str, str]:
    """-> (ISO text, kind) kind: date, utc, local (has TZID), floating."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", v):
        try:
            return datetime.strptime(v[:8], "%Y%m%d").date().isoformat(), "date"
        except ValueError:
            return v, "date"
    m = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", v)
    if not m:
        return v, "unknown"
    try:
        dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return v, "unknown"
    if m.group(3):
        return dt.isoformat() + "Z", "utc"
    return dt.isoformat(), "local" if params.get("TZID") else "floating"


def _ordinal(n: int) -> str:
    if n == -1:
        return "last"
    if n < 0:
        return f"{_ordinal(-n)} from last"
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def rrule_text(rule: str) -> str:
    """'FREQ=MONTHLY;UNTIL=20240630T235959Z;BYDAY=1TU' -> 'monthly on the 1st
    Tuesday, until 2024-06-30T23:59:59Z'."""
    p = dict(x.split("=", 1) for x in rule.split(";") if "=" in x)
    p = {k.upper(): v for k, v in p.items()}
    freq = p.get("FREQ", "").lower()
    iv = int(p.get("INTERVAL", "1") or 1)
    unit = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year", "hourly": "hour",
            "minutely": "minute", "secondly": "second"}.get(freq, freq)
    s = freq if iv == 1 else f"every {iv} {unit}s"
    if "BYDAY" in p:
        days = []
        for d in p["BYDAY"].split(","):
            m = re.fullmatch(r"([+-]?\d+)?([A-Z]{2})", d.strip().upper())
            if not m:
                days.append(d)
                continue
            name = DAYS.get(m.group(2), m.group(2))
            days.append(f"the {_ordinal(int(m.group(1)))} {name}" if m.group(1) else name)
        s += " on " + ", ".join(days)
    if "BYMONTHDAY" in p:
        s += " on day " + ", ".join(p["BYMONTHDAY"].split(","))
    if "BYMONTH" in p:
        s += " in " + ", ".join(MONTHS[int(x)] if x.isdigit() and 0 < int(x) <= 12 else x for x in p["BYMONTH"].split(","))
    if "BYSETPOS" in p:
        s += f" (position {p['BYSETPOS']})"
    if "COUNT" in p:
        s += f", {p['COUNT']} times"
    if "UNTIL" in p:
        s += f", until {ics_time(p['UNTIL'], {})[0]}"
    if "WKST" in p:
        s += f" (week starts {DAYS.get(p['WKST'].upper(), p['WKST'])})"
    return s


def _duration(v: str) -> timedelta | None:
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        return None
    sign, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sign == "-" else td


def _who(value: str, params: dict) -> str:
    addr = re.sub(r"^mailto:", "", value.strip(), flags=re.I)
    cn = params.get("CN")
    return f"{cn} <{addr}>" if cn else addr


def unfold(text: str) -> list[tuple[int, str]]:
    """Physical lines -> [(first physical line number, logical line)]."""
    out: list[list] = []
    for i, ln in enumerate(re.split(r"\r\n|\n|\r", text), 1):
        if ln[:1] in (" ", "\t") and out:
            out[-1][1] += ln[1:]
        else:
            out.append([i, ln])
    return [(a, b) for a, b in out]


@reader
class IcsReader(Reader):
    name = "icalendar"
    version = 1
    types = ("ics",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, _enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        lines = unfold(text)
        stack: list[str] = []
        cal: dict = {}
        tzids: set = set()
        ev = None
        n_ev = 0
        counts = {"events": 0, "recurring": 0, "overrides": 0, "cancelled": 0}
        for no, ln in lines:
            if not ln.strip():
                continue
            sp = split_content_line(ln)
            if not sp:
                continue
            name, params, value = sp
            if name == "BEGIN":
                stack.append(value.strip().upper())
                if stack[-1] in ("VEVENT", "VTODO", "VJOURNAL"):
                    ev = {"_start": no, "_kind": stack[-1], "props": []}
                continue
            if name == "END":
                comp = value.strip().upper()
                if comp in ("VEVENT", "VTODO", "VJOURNAL") and ev is not None:
                    n_ev += 1
                    ev["_end"] = no
                    out.blocks.append(self._event(ev, cal, n_ev, counts))
                    ev = None
                if stack:
                    stack.pop()
                continue
            top = stack[-1] if stack else ""
            if top == "VCALENDAR":
                cal[name] = _unescape(value)
            elif top == "VTIMEZONE" and name == "TZID":
                tzids.add(value.strip())
            elif ev is not None and top == ev["_kind"]:
                ev["props"].append((name, params, value))
        if not n_ev and not cal:
            raise ReadError("icalendar: no VCALENDAR content")
        odd = sorted(z for z in tzids if "/" not in z and z.upper() != "UTC")
        if odd:
            out.notes.append("non-IANA TZID names (Windows/Outlook): " + ", ".join(
                f"{z} -> {WINDOWS_TZ.get(z.lower(), 'unknown')}" for z in odd))
        out.notes.append(f"{counts['events']} events: {counts['recurring']} recurring series, "
                         f"{counts['overrides']} overridden occurrences, {counts['cancelled']} cancelled; recurrences not expanded")
        return out

    def _event(self, ev: dict, cal: dict, n: int, counts: dict) -> Block:
        f: dict = {}
        tags = ["calendar-event"]
        exdates: list = []
        rdates: list = []
        attendees: list = []
        counts["events"] += 1
        for name, params, value in ev["props"]:
            if name in ("DTSTART", "DTEND", "DUE", "RECURRENCE-ID"):
                iso, kind = ics_time(value, params)
                key = {"DTSTART": "start", "DTEND": "end", "DUE": "due", "RECURRENCE-ID": "recurrence_id"}[name]
                f[key] = iso
                f[f"{key}_raw"] = value.strip()
                if params.get("TZID"):
                    f[f"{key}_tzid"] = params["TZID"]
                if name == "DTSTART":
                    f["time_kind"] = kind
                    if kind == "date":
                        f["all_day"] = True
                        tags.append("all-day")
                    elif kind == "floating":
                        tags.append("floating-time")
            elif name == "EXDATE":
                for v in value.split(","):
                    exdates.append(ics_time(v, params)[0])
            elif name == "RDATE":
                for v in value.split(","):
                    rdates.append(ics_time(v, params)[0])
            elif name == "RRULE":
                f["rrule"] = value.strip()
                f["rrule_text"] = rrule_text(value.strip())
            elif name == "DURATION":
                f["duration"] = value.strip()
            elif name == "ATTENDEE":
                attendees.append(_who(value, params) + (f" ({params['PARTSTAT'].lower()})" if params.get("PARTSTAT") else ""))
            elif name == "ORGANIZER":
                f["organizer"] = _who(value, params)
            elif name in ("SUMMARY", "DESCRIPTION", "LOCATION", "STATUS", "UID", "SEQUENCE", "TRANSP", "CLASS",
                          "CATEGORIES", "URL", "DTSTAMP", "LAST-MODIFIED", "CREATED", "PRIORITY"):
                f[name.lower().replace("-", "_")] = _unescape(value)
        if exdates:
            f["exdates"] = exdates
        if rdates:
            f["rdates"] = rdates
        if attendees:
            f["attendees"] = attendees
        tz = f.get("start_tzid")
        if tz:
            f["tz_iana"] = tz if "/" in tz else WINDOWS_TZ.get(tz.lower())
            if "/" not in tz:
                tags.append("windows-tzid")
        if "end" not in f and f.get("duration") and f.get("start") and "T" in f["start"]:
            td = _duration(f["duration"])
            if td is not None:
                st = f["start"].rstrip("Z")
                f["end"] = (datetime.fromisoformat(st) + td).isoformat() + ("Z" if f["start"].endswith("Z") else "")
                f["end_computed"] = True
        if cal.get("X-WR-CALNAME"):
            f["calendar"] = cal["X-WR-CALNAME"]
        status = (f.get("status") or "").upper()
        if f.get("rrule"):
            tags.append("recurring")
            counts["recurring"] += 1
        if f.get("recurrence_id"):
            tags.append("override")
            counts["overrides"] += 1
        if status == "CANCELLED":
            tags.append("cancelled")
            counts["cancelled"] += 1
            if f.get("recurrence_id"):
                tags.append("cancelled-override")
        if exdates:
            tags.append("exdates")
        when = f.get("start", "?")
        if f.get("end"):
            when += f" to {f['end']}"
        if f.get("start_tzid"):
            when += f" ({f['start_tzid']}" + (f", {f['tz_iana']}" if f.get("tz_iana") and f["tz_iana"] != tz else "") + ")"
        elif f.get("time_kind") == "floating":
            when += " (floating local time, no zone)"
        elif f.get("time_kind") == "utc":
            when += " (UTC)"
        lines = [f"{'Event' if ev['_kind'] == 'VEVENT' else ev['_kind'][1:].title()}: {f.get('summary', '(no title)')}",
                 f"When: {when}"]
        if f.get("duration"):
            lines.append(f"Duration: {f['duration']}")
        if f.get("rrule"):
            lines.append(f"Repeats: {f['rrule_text']} (RRULE {f['rrule']})")
        if exdates:
            lines.append("Excluded dates (EXDATE): " + ", ".join(exdates))
        if rdates:
            lines.append("Extra dates (RDATE): " + ", ".join(rdates))
        if f.get("recurrence_id"):
            lines.append(f"Overrides the occurrence of {f['recurrence_id']}" + (" - CANCELLED" if status == "CANCELLED" else ""))
        for k, label in (("status", "Status"), ("location", "Location"), ("organizer", "Organizer"),
                         ("calendar", "Calendar"), ("uid", "UID"), ("sequence", "Sequence")):
            if f.get(k):
                lines.append(f"{label}: {f[k]}")
        if attendees:
            lines.append("Attendees: " + "; ".join(attendees))
        if f.get("description"):
            lines.append(f"Description: {f['description']}")
        return Block("event", "\n".join(lines), f"lines {ev['_start']}-{ev['_end']}", fields=f, tags=tags)


# =============================================================================== vCard

def _qp_decode(value: str, charset: str, notes: list) -> str:
    v = value
    if re.search(r"==[0-9A-Fa-f]{2}", v):
        # a soft line break "=\r\n" whose line break was lost glues "=" to the next escape
        v = re.sub(r"=(?==[0-9A-Fa-f]{2})", "", v)
        notes.append("repaired a quoted-printable soft line break that lost its line ending")
    raw = quopri.decodestring(v.encode("latin-1", "replace"))
    cs = (charset or "utf-8").lower()
    cs = {"windows-1252": "cp1252", "iso-8859-1": "latin-1"}.get(cs, cs)
    try:
        return raw.decode(cs)
    except (LookupError, UnicodeDecodeError):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp1252", "replace")


def vcard_lines(text: str) -> list[tuple[int, str]]:
    """Unfold: 3.0/4.0 continuation lines start with space/tab; 2.1
    quoted-printable values continue after a line that ends in '='."""
    out: list[list] = []
    phys = re.split(r"\r\n|\n|\r", text)
    i = 0
    while i < len(phys):
        ln = phys[i]
        no = i + 1
        if ln[:1] in (" ", "\t") and out:
            out[-1][1] += ln[1:]
            i += 1
            continue
        if re.search(r"ENCODING=QUOTED-PRINTABLE|;QUOTED-PRINTABLE", ln.split(":", 1)[0], re.I):
            while ln.endswith("=") and i + 1 < len(phys):
                i += 1
                ln = ln[:-1] + phys[i].lstrip(" \t") if phys[i][:1] in (" ", "\t") else ln[:-1] + phys[i]
        out.append([no, ln])
        i += 1
    return [(a, b) for a, b in out]


VCARD_COLS = ["version", "fn", "family_name", "given_name", "org", "title", "tel", "tel_cell", "tel_work", "tel_home",
              "tel_fax", "email", "adr", "note", "rev", "bday", "url", "uid", "categories"]


@reader
class VcardReader(Reader):
    name = "vcard"
    version = 1
    types = ("vcf",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        qnotes: list = []
        cards = []
        cur = None
        for no, ln in vcard_lines(text):
            if not ln.strip():
                continue
            sp = split_content_line(ln)
            if not sp:
                continue
            name, params, value = sp
            if name == "BEGIN" and value.strip().upper() == "VCARD":
                cur = {"start": no, "props": []}
                continue
            if name == "END" and value.strip().upper() == "VCARD":
                if cur is not None:
                    cur["end"] = no
                    cards.append(cur)
                cur = None
                continue
            if cur is not None:
                cur["props"].append((name, params, value))
        if not cards:
            raise ReadError("vcard: no BEGIN:VCARD ... END:VCARD")
        t = Table("contacts", VCARD_COLS + ["_tags"])
        n_qp = 0
        for k, c in enumerate(cards, 1):
            f: dict = {}
            tags = ["contact"]
            tels, emails, adrs = [], [], []
            for name, params, value in c["props"]:
                encd = (params.get("ENCODING") or "").upper()
                types = params.get("TYPE", [])
                if "QUOTED-PRINTABLE" in types:
                    encd = "QUOTED-PRINTABLE"
                    types = [x for x in types if x != "QUOTED-PRINTABLE"]
                raw = value
                if encd == "QUOTED-PRINTABLE":
                    value = _qp_decode(value, params.get("CHARSET", "utf-8"), qnotes)
                    n_qp += 1
                    if "quoted-printable" not in tags:
                        tags.append("quoted-printable")
                elif encd in ("B", "BASE64"):
                    if name in ("PHOTO", "LOGO", "SOUND", "KEY"):
                        f[name.lower()] = f"<{len(value)} chars of base64 {name.lower()}>"
                        continue
                    try:
                        value = base64.b64decode(value).decode(params.get("CHARSET", "utf-8"), "replace")
                    except Exception:
                        pass
                types = [x for x in types if x not in ("PREF", "INTERNET", "VOICE", "X400")] + \
                        (["PREF"] if "PREF" in types or params.get("PREF") else [])
                if name == "VERSION":
                    f["version"] = value.strip()
                elif name == "N":
                    parts = [_unescape(x) for x in re.split(r"(?<!\\);", value)] + [""] * 5
                    f["family_name"], f["given_name"] = parts[0] or None, parts[1] or None
                    f["n"] = " ".join(x for x in (parts[3], parts[1], parts[2], parts[0], parts[4]) if x)
                elif name in ("FN", "TITLE", "ROLE", "NOTE", "BDAY", "REV", "URL", "UID", "NICKNAME", "CATEGORIES"):
                    f[name.lower()] = _unescape(value)
                    if raw != value:
                        f[f"{name.lower()}_raw"] = raw
                elif name == "ORG":
                    f["org"] = " / ".join(_unescape(x) for x in re.split(r"(?<!\\);", value) if x)
                elif name == "TEL":
                    tels.append((value.strip(), types))
                elif name == "EMAIL":
                    emails.append((value.strip(), types))
                elif name == "ADR":
                    parts = [_unescape(x) for x in re.split(r"(?<!\\);", value)]
                    adrs.append((", ".join(x for x in parts if x.strip()), types))
                elif name.startswith("X-"):
                    f[name.lower()] = _unescape(value)
            fmt = lambda v, ty: v + (f" ({', '.join(x.lower() for x in ty)})" if ty else "")   # noqa: E731
            if tels:
                f["tel"] = [fmt(v, ty) for v, ty in tels]
                for kind in ("CELL", "WORK", "HOME", "FAX"):
                    hit = [v for v, ty in tels if kind in ty]
                    if hit:
                        f[f"tel_{kind.lower()}"] = hit[0]
            if emails:
                f["email"] = [fmt(v, ty) for v, ty in emails]
            if adrs:
                f["adr"] = [fmt(v, ty) for v, ty in adrs]
            if f.get("rev"):
                m = re.fullmatch(r"(\d{4})-?(\d\d)-?(\d\d)(?:T(\d\d):?(\d\d):?(\d\d)Z?)?", f["rev"].strip())
                if m:
                    f["rev_raw"] = f["rev"]
                    y, mo, d, h, mi, s = m.groups()
                    f["rev"] = f"{y}-{mo}-{d}" + (f"T{h}:{mi}:{s}Z" if h else "")
            label = f.get("fn") or f.get("n") or f"card {k}"
            lines = [f"Contact: {label}"]
            for key, lab in (("org", "Organization"), ("title", "Title"), ("tel", "Phone"), ("email", "Email"),
                             ("adr", "Address"), ("note", "Note"), ("bday", "Birthday"), ("url", "URL"),
                             ("rev", "Revised"), ("version", "vCard version")):
                v = f.get(key)
                if v:
                    lines.append(f"{lab}: {'; '.join(v) if isinstance(v, list) else v}")
            loc = f"lines {c['start']}-{c.get('end', c['start'])}"
            out.blocks.append(Block("record", "\n".join(lines), loc, fields=f, tags=tags))
            row = []
            for col in VCARD_COLS:
                v = f.get(col)
                row.append("; ".join(v) if isinstance(v, list) else v)
            row.append(",".join(x for x in tags if x != "contact") or None)
            t.add(row, f"line {c['start']}")
        t.tags.append("vcard")
        out.tables.append(t)
        if n_qp:
            out.notes.append(f"{n_qp} quoted-printable values decoded")
        for q in sorted(set(qnotes)):
            out.notes.append(f"{q} ({qnotes.count(q)}x)")
        versions = sorted({r[0] for r in t.rows if r[0]})
        out.blocks.insert(0, Block("table_summary",
                                   f"vCard file {path.rsplit('/', 1)[-1]}: {len(cards)} contacts, vCard version "
                                   f"{', '.join(versions) or '?'}, text encoding {enc}.\nColumns: {', '.join(VCARD_COLS)}"
                                   + (f"\n{n_qp} quoted-printable values decoded." if n_qp else ""),
                                   "file", fields={"rows": len(cards)}, tags=["vcard"]))
        return out
