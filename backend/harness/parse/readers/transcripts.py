"""WebVTT caption files (Zoom/Teams recordings).

Cues are grouped into blocks of about 8 consecutive cues; a block is cut
early at a speaker change rather than in the middle of one person's turn.
Speakers come from <v Name> voice tags, or from a "Name: " prefix when most
cues have one. Caption words are kept exactly as captioned (auto-caption
errors stay); only markup tags are removed and HTML entities decoded."""
from __future__ import annotations

import html
import re

from harness.parse.model import Block, Parsed, ReadError
from harness.parse.readers.base import Reader, reader
from harness.parse.textcodec import decode

GROUP = 8
_TIMING = re.compile(r"^\s*((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?)\s+-->\s+((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?)(.*)$")
_VOICE = re.compile(r"<v(?:\.[\w.-]+)?\s+([^>]+)>")
_TAG = re.compile(r"</?(?:v|c|i|b|u|ruby|rt|lang)(?:[.\s][^>]*)?>|<\d{2}:\d{2}[^>]*>")
_PREFIX = re.compile(r"^([A-Z][\w'’.-]*(?: [A-Z][\w'’.-]*){0,3}|Speaker \d+|Unknown Speaker):\s+(.*)$", re.S)


def vtt_time(s: str) -> str:
    """'1:02.5' / '00:01:02.500' -> '00:01:02.500'."""
    s = s.replace(",", ".")
    main, _, frac = s.partition(".")
    parts = [int(x) for x in main.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, sec = parts
    return f"{h:02d}:{m:02d}:{sec:02d}.{(frac + '000')[:3]}"


def parse_vtt(text: str) -> tuple[list[dict], list[str]]:
    """-> (cues [{n, id, start, end, speaker, text, line}], notes)."""
    notes: list[str] = []
    lines = re.split(r"\r\n|\n|\r", text.lstrip("﻿"))
    if not lines or not lines[0].startswith("WEBVTT"):
        raise ReadError("webvtt: no WEBVTT header")
    cues = []
    i = 1
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        blk_start = i
        blk = []
        while i < len(lines) and lines[i].strip():
            blk.append(lines[i])
            i += 1
        head = blk[0].strip()
        if head.startswith(("NOTE", "STYLE", "REGION")) and "-->" not in head:
            continue
        ident = None
        if not _TIMING.match(blk[0]):
            ident = head
            blk = blk[1:]
        if not blk or not _TIMING.match(blk[0]):
            notes.append(f"line {blk_start + 1}: block without a cue timing line skipped")
            continue
        m = _TIMING.match(blk[0])
        payload = "\n".join(blk[1:])
        speaker = None
        vm = _VOICE.search(payload)
        if vm:
            speaker = vm.group(1).strip()
        clean = html.unescape(_TAG.sub("", payload)).strip()
        cues.append({"n": len(cues) + 1, "id": ident, "start": vtt_time(m.group(1)), "end": vtt_time(m.group(2)),
                     "speaker": speaker, "text": clean, "line": blk_start + 1})
    # Zoom style "Name: text" when there are no voice tags
    if cues and not any(c["speaker"] for c in cues):
        hits = [_PREFIX.match(c["text"]) for c in cues]
        if sum(1 for h in hits if h) >= 0.6 * len(cues):
            for c, h in zip(cues, hits):
                if h:
                    c["speaker"], c["text"] = h.group(1), h.group(2)
            notes.append("speakers taken from 'Name: ' prefixes")
    return cues, notes


def group_cues(cues: list[dict], size: int = GROUP) -> list[list[dict]]:
    """Chunks of about `size` cues; when a chunk is full in the middle of a
    speaker's run, cut at the last speaker change if that keeps half a chunk."""
    out = []
    i = 0
    while i < len(cues):
        j = min(len(cues), i + size)
        if j < len(cues) and cues[j]["speaker"] and cues[j]["speaker"] == cues[j - 1]["speaker"]:
            for k in range(j - 1, i + size // 2 - 1, -1):
                if cues[k]["speaker"] != cues[k - 1]["speaker"]:
                    j = k
                    break
        out.append(cues[i:j])
        i = j
    return out


@reader
class WebVttReader(Reader):
    name = "webvtt"
    version = 1
    types = ("vtt",)
    family = "data"

    def read(self, data: bytes, path: str, ctx) -> Parsed:
        text, _enc, dnotes = decode(data)
        cues, notes = parse_vtt(text)
        out = Parsed(notes=list(dnotes) + notes)
        if not cues:
            out.notes.append("webvtt: header only, no cues")
            return out
        for g in group_cues(cues):
            speakers = []
            for c in g:
                if c["speaker"] and c["speaker"] not in speakers:
                    speakers.append(c["speaker"])
            lines = [f"{c['speaker']}: {c['text']}" if c["speaker"] else c["text"] for c in g]
            a, b = g[0], g[-1]
            loc = f"cues {a['n']}-{b['n']} ({a['start']}-{b['end']})" if a is not b else f"cue {a['n']} ({a['start']}-{a['end']})"
            fields = {"speakers": speakers, "start": a["start"], "end": b["end"], "first_cue": a["n"], "last_cue": b["n"]}
            if len(speakers) == 1:
                fields["speaker"] = speakers[0]
            tags = ["transcript", "caption"]
            if any(s.lower().startswith("unknown speaker") for s in speakers):
                tags.append("unknown-speaker")
            out.blocks.append(Block("cue", "\n".join(lines), loc, fields=fields, tags=tags))
        spk = sorted({c["speaker"] for c in cues if c["speaker"]})
        out.notes.append(f"{len(cues)} cues in {len(out.blocks)} blocks, {len(spk)} speakers, "
                         f"{cues[0]['start']} to {cues[-1]['end']}")
        return out
