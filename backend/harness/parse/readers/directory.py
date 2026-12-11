"""LDIF directory exports (Active Directory, OpenLDAP).

One block per entry and one table row per entry. Folded lines (a line that
starts with one space continues the previous one) are joined. Base64 values
("attr:: ...") are decoded: text when it is UTF-8 text, a SID string
(S-1-5-21-...) for objectSid/sIDHistory, a GUID for objectGUID, hex
otherwise; the base64 is kept in "<attr>_base64". Entries under a disabled
OU, or with the ACCOUNTDISABLE bit in userAccountControl, are tagged."""
from __future__ import annotations

import base64
import binascii
import re
import uuid

from harness.parse.model import Block, Parsed, ReadError, Table
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode

UAC_FLAGS = [(0x0002, "ACCOUNTDISABLE"), (0x0010, "LOCKOUT"), (0x0020, "PASSWD_NOTREQD"),
             (0x0200, "NORMAL_ACCOUNT"), (0x0800, "INTERDOMAIN_TRUST_ACCOUNT"), (0x1000, "WORKSTATION_TRUST_ACCOUNT"),
             (0x2000, "SERVER_TRUST_ACCOUNT"), (0x10000, "DONT_EXPIRE_PASSWORD"), (0x40000, "SMARTCARD_REQUIRED"),
             (0x800000, "PASSWORD_EXPIRED")]
_DISABLED_OU = re.compile(r"\bOU=[^,]*(disabled|terminated|termed|deprovision|former|inactive|leaver)", re.I)


def sid_to_str(b: bytes) -> str | None:
    """Binary Windows SID -> 'S-1-5-21-...'. None when the bytes are not a SID."""
    if len(b) < 8 or b[0] != 1:
        return None
    n = b[1]
    if len(b) != 8 + 4 * n:
        return None
    auth = int.from_bytes(b[2:8], "big")
    subs = [int.from_bytes(b[8 + 4 * i:12 + 4 * i], "little") for i in range(n)]
    return "S-1-" + "-".join(str(x) for x in [auth] + subs)


def _decode_b64(attr: str, b64: str) -> tuple[str, str]:
    """-> (value, how): how in text, sid, guid, hex."""
    try:
        raw = base64.b64decode(b64.strip(), validate=False)
    except (binascii.Error, ValueError):
        return b64, "invalid-base64"
    low = attr.lower()
    if low in ("objectsid", "sidhistory", "securityidentifier", "tokengroups"):
        s = sid_to_str(raw)
        if s:
            return s, "sid"
    if low in ("objectguid", "msexchmailboxguid", "ms-ds-consistencyguid") and len(raw) == 16:
        return str(uuid.UUID(bytes_le=raw)), "guid"
    try:
        txt = raw.decode("utf-8")
        if all(c.isprintable() or c in "\r\n\t" for c in txt):
            return txt, "text"
    except UnicodeDecodeError:
        pass
    return raw.hex(), "hex"


def _gen_time(v: str) -> str | None:
    """AD generalized time 20190102120000.0Z -> 2019-01-02T12:00:00Z."""
    m = re.match(r"^(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)(?:[.,]\d+)?(Z|[+-]\d{4})?$", v.strip())
    if not m:
        return None
    y, mo, d, h, mi, s, tz = m.groups()
    tz = "Z" if tz in (None, "Z") else f"{tz[:3]}:{tz[3:]}"
    return f"{y}-{mo}-{d}T{h}:{mi}:{s}{tz}"


def ldif_entries(text: str) -> list[tuple[int, int, list[tuple[str, str, str]]]]:
    """-> [(first line, last line, [(attr, kind ':'/'::'/':<', value)])]."""
    entries = []
    cur: list = []
    start = end = 0
    logical: list[list] = []        # [line_no, text, last line_no]
    in_comment = False
    for i, ln in enumerate(text.splitlines(), 1):
        if ln.startswith(" ") and (in_comment or (logical and logical[-1][1] is not None)):
            if not in_comment:
                logical[-1][1] += ln[1:]
                logical[-1][2] = i
            continue
        in_comment = ln.startswith("#")
        if in_comment:
            continue
        logical.append([i, ln if ln.strip() else None, i])
    for no, ln, last in logical:
        if ln is None:
            if cur:
                entries.append((start, end, cur))
                cur = []
            continue
        m = re.match(r"^([A-Za-z0-9][\w;.-]*)(::|:<|:)\s?(.*)$", ln)
        if not m:
            continue
        attr, kind, val = m.groups()
        if attr.lower() == "version" and not cur:
            continue
        if not cur:
            start = no
        cur.append((attr, kind, val))
        end = last
    if cur:
        entries.append((start, end, cur))
    return entries


@reader
class LdifReader(Reader):
    name = "ldif"
    version = 1
    types = ("ldif",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, _enc, dnotes = decode(data)
        out = Parsed(notes=list(dnotes))
        entries = ldif_entries(text)
        if not entries:
            raise ReadError("ldif: no entries")
        records, locs = [], []
        b64_count: dict = {}
        disabled_ou = disabled_uac = 0
        for a, b, attrs in entries:
            fields: dict = {}
            tags = ["directory-entry"]
            for attr, kind, val in attrs:
                if kind == "::":
                    dec, how = _decode_b64(attr, val)
                    fields.setdefault(attr, [])
                    fields.setdefault(f"{attr}_base64", []).append(val)
                    b64_count[how] = b64_count.get(how, 0) + 1
                    if "base64" not in tags:
                        tags.append("base64")
                    if how == "sid" and "sid" not in tags:
                        tags.append("sid")
                    val = dec
                elif kind == ":<":
                    val = f"<url {val.strip()}>"
                fields.setdefault(attr, []).append(val)
            # single values as scalars
            fields = {k: (v[0] if len(v) == 1 else v) for k, v in fields.items()}
            dn = fields.get("dn")
            dn = dn if isinstance(dn, str) else (dn[0] if dn else "")
            if _DISABLED_OU.search(dn or ""):
                tags.append("disabled-ou")
                disabled_ou += 1
            uac = fields.get("userAccountControl")
            if isinstance(uac, str) and uac.strip().lstrip("-").isdigit():
                u = int(uac)
                fields["userAccountControl_flags"] = ", ".join(n for bit, n in UAC_FLAGS if u & bit) or None
                if u & 2:
                    tags.append("account-disabled")
                    disabled_uac += 1
            for k in list(fields):
                if k.lower() in ("whencreated", "whenchanged", "createtimestamp", "modifytimestamp") and isinstance(fields[k], str):
                    iso = _gen_time(fields[k])
                    if iso:
                        fields[f"{k}_raw"] = fields[k]
                        fields[k] = iso
            m = re.match(r"^\s*(?:CN|uid)=((?:[^,\\]|\\.)+)", dn or "", re.I)
            label = m.group(1).replace("\\,", ",") if m else dn
            text_lines = [f"Directory entry: {label}"]
            for k, v in fields.items():
                if k.endswith(("_base64", "_raw")):
                    continue
                text_lines.append(f"{k}: {'; '.join(v) if isinstance(v, list) else v}")
            if "disabled-ou" in tags:
                text_lines.append("(entry is in a disabled-users OU)")
            loc = f"line {a}" if a == b else f"lines {a}-{b}"
            out.blocks.append(Block("record", "\n".join(text_lines), loc, fields=fields, tags=tags))
            row = {k: ("; ".join(v) if isinstance(v, list) else v) for k, v in fields.items()}
            row["_tags"] = ",".join(t for t in tags if t != "directory-entry") or None
            records.append(row)
            locs.append(f"line {a}")
        cols: dict = {"dn": None}
        for r in records:
            for k in r:
                cols.setdefault(k, None)
        cols.pop("_tags", None)
        order = list(cols) + ["_tags"]
        t = Table("entries", order)
        for r, loc in zip(records, locs):
            t.add([r.get(c) for c in order], loc)
        t.tags.append("ldif")
        out.tables.append(t)
        if b64_count:
            out.notes.append("base64 values decoded: " + ", ".join(f"{k} {v}" for k, v in b64_count.items()))
        ou_counts: dict = {}
        for r in records:
            m = re.search(r",(OU=.*?),DC=", r.get("dn") or "", re.I)
            if m:
                ou_counts[m.group(1)] = ou_counts.get(m.group(1), 0) + 1
        summ = [f"LDIF export {path.rsplit('/', 1)[-1]}: {len(records)} entries.",
                "Attributes: " + ", ".join(c for c in order if not c.endswith(("_base64", "_raw")))]
        if ou_counts:
            summ.append("Entries by OU: " + "; ".join(f"{k} {v}" for k, v in sorted(ou_counts.items())))
        if disabled_ou or disabled_uac:
            summ.append(f"Disabled: {disabled_ou} entries in a disabled OU, {disabled_uac} with ACCOUNTDISABLE set.")
        if b64_count:
            summ.append("Decoded base64: " + ", ".join(f"{k} {v}" for k, v in b64_count.items()))
        out.blocks.insert(0, Block("table_summary", "\n".join(summ), "file",
                                   fields={"rows": len(records), "disabled_ou": disabled_ou, "disabled_uac": disabled_uac},
                                   tags=["ldif"]))
        return out
