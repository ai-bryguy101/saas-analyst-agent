from __future__ import annotations

import re

from harness.registry import Part, register

TOKEN = re.compile(r"\S+")


@register("tokenizer", "whitespace")
class Whitespace(Part):
    """One token per run of non-space characters. Crude, free, no download."""
    name = "whitespace"

    def spans(self, text):
        return [m.span() for m in TOKEN.finditer(text)]

    def count(self, text):
        return len(TOKEN.findall(text))
