"""Small helpers that the paid parts share: API keys, one JSON POST, a rough
token count.

Keys come from the environment or from the git-ignored .env file at the repo
root (ADR-0014). A key is never logged, written to a run folder or put in an
error message.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path


class MissingKey(RuntimeError):
    pass


def _dotenv_value(name: str) -> str | None:
    here = Path(__file__).resolve()
    for d in here.parents:
        f = d / ".env"
        if f.is_file():
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def api_key(env: str) -> str:
    """The key in environment variable `env`, else the line `env=...` in .env."""
    k = (os.environ.get(env) or "").strip() or _dotenv_value(env)
    if k:
        return k
    raise MissingKey(f"No {env}. Put {env}=... in the repo's .env file (git-ignored) "
                     "or the environment.")


def redact(text: str, secret: str | None) -> str:
    """Remove a key from text before it goes into an error message."""
    return text.replace(secret, "[key]") if secret else text


def post_json(url: str, body: dict, headers: dict, timeout: float) -> tuple[int, dict]:
    """POST JSON, return (status, parsed body). Network failures raise OSError."""
    req = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def rough_tokens(*parts) -> int:
    """A deliberately high token guess for the spend check: JSON characters / 3.
    (Plain English runs about 4 characters a token; newer tokenizers count
    more, so dividing by 3 errs on the side of a higher cost.)"""
    n = 0
    for p in parts:
        n += len(p) if isinstance(p, str) else len(json.dumps(p, default=str))
    return n // 3 + 1
