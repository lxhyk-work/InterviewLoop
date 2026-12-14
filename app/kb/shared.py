"""Shared, read-only sources. Never take filesystem paths from tools or HTTP."""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from app.config import DATA_DIR
from app.kb.library import Library


@lru_cache(maxsize=1)
def get_library() -> Library:
    root = Path(os.environ.get("INTERVIEWLOOP_LIBRARY") or DATA_DIR / "library").expanduser()
    resumes = Path(os.environ.get("INTERVIEWLOOP_RESUMES") or DATA_DIR / "resumes").expanduser()
    return Library(root, resumes, DATA_DIR / "retrieval")
