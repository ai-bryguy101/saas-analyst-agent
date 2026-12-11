"""Turn bytes into text the same way for every reader.

Old files come in many encodings. The rules, in order:
  1. A byte order mark (BOM) wins: UTF-8, UTF-16 LE or UTF-16 BE.
  2. Bytes that are valid UTF-8 are UTF-8.
  3. Otherwise each line is tried on its own: UTF-8 where it is valid,
     Windows-1252 (cp1252) where it is not. One file can hold both
     (the lockbox feed pastes two banks together).
  4. Lines that were UTF-8 decoded twice ("CafÃ©") are repaired.
  5. Text is normalised to NFC, so "e + accent" and "é" match in search.
Every step that changed something is reported, for the coverage report."""
from __future__ import annotations

import re
import unicodedata

BOMS = [(b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")]
_MOJIBAKE = re.compile("[ÃÂâ][\u0080-¿‘-›€ŒœŠšŸŽžƒˆ˜]")


def looks_utf16(data: bytes) -> str | None:
    """UTF-16 without a BOM: every other byte is zero in ASCII-heavy text."""
    sample = data[:2000]
    if len(sample) < 8:
        return None
    even = sample[0::2].count(0) / max(1, len(sample[0::2]))
    odd = sample[1::2].count(0) / max(1, len(sample[1::2]))
    if odd > 0.4 and even < 0.05:
        return "utf-16-le"
    if even > 0.4 and odd < 0.05:
        return "utf-16-be"
    return None


def fix_mojibake(line: str) -> tuple[str, bool]:
    """'CafÃ©' -> 'Café' when the line round-trips cleanly."""
    if not _MOJIBAKE.search(line):
        return line, False
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = line.encode(enc).decode("utf-8")
            return fixed, True
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return line, False


def decode(data: bytes) -> tuple[str, str, list[str]]:
    """Returns (text, encoding label, notes)."""
    notes: list[str] = []
    for bom, enc in BOMS:
        if data.startswith(bom):
            text = data.decode(enc, errors="replace")
            return _finish(text, enc, notes)
    u16 = looks_utf16(data)
    if u16:
        return _finish(data.decode(u16, errors="replace"), u16, notes + [f"{u16} without BOM"])
    try:
        return _finish(data.decode("utf-8"), "utf-8", notes)
    except UnicodeDecodeError:
        pass
    out, used = [], set()
    for raw in data.splitlines(keepends=True):
        if raw.isascii():                      # plain ASCII fits both; says nothing
            out.append(raw.decode("ascii"))
            continue
        try:
            out.append(raw.decode("utf-8")); used.add("utf-8")
        except UnicodeDecodeError:
            out.append(raw.decode("cp1252", errors="replace")); used.add("cp1252")
    enc = "+".join(sorted(used)) or "cp1252"
    if len(used) > 1:
        notes.append("mixed encodings line by line: " + enc)
    return _finish("".join(out), enc, notes)


def _finish(text: str, enc: str, notes: list[str]) -> tuple[str, str, list[str]]:
    lines = text.splitlines(keepends=True)
    fixed_n = 0
    for i, ln in enumerate(lines):
        new, did = fix_mojibake(ln)
        if did:
            lines[i] = new; fixed_n += 1
    if fixed_n:
        notes.append(f"repaired {fixed_n} double-encoded lines")
    text = "".join(lines)
    nfc = unicodedata.normalize("NFC", text)
    if nfc != text:
        notes.append("normalised to NFC")
    return nfc.replace("\x00", ""), enc, notes


def garbage_ratio(text: str) -> float:
    """Share of characters that signal a wrong decode: replacement marks,
    control characters and leftover mojibake pairs. Above ~2% is flagged."""
    if not text:
        return 0.0
    bad = text.count("�")
    bad += sum(1 for c in text if (ord(c) < 32 and c not in "\t\n\r\f\v"))
    bad += 2 * len(_MOJIBAKE.findall(text))
    return bad / len(text)
