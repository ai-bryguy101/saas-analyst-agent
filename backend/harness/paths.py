"""Where things live. HARNESS_ROOT and HARNESS_RESULTS override for tests."""
from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    env = os.environ.get("HARNESS_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "data" / "GOLDEN_FACTS.yaml").exists():
            return p
    raise RuntimeError("cannot find the repo root (data/GOLDEN_FACTS.yaml)")


def results_dir() -> Path:
    env = os.environ.get("HARNESS_RESULTS")
    return Path(env).resolve() if env else repo_root() / "results"


def index_root() -> Path:
    env = os.environ.get("HARNESS_INDEXES")
    return Path(env).resolve() if env else repo_root() / ".harness" / "indexes"
