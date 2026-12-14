"""Read only known visible fields in the local Antigravity desktop archive."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname
from uuid import UUID


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def _same_workspace(raw: str, root: Path) -> bool:
    try:
        uris = json.loads(raw)
        if not isinstance(uris, list) or len(uris) != 1 or not isinstance(uris[0], str):
            return False
        uri = urlsplit(uris[0])
        if uri.scheme != "file" or uri.netloc or unquote(uri.path).startswith("//"):
            return False
        path = uri.path
        if path.startswith("/") and path[1:2].isalpha() and path[2:5].lower() == "%3a":
            path = path[:2] + ":" + path[5:]
        return Path(url2pathname(path)).resolve() == root.resolve()
    except (ValueError, TypeError, OSError):
        return False


def gemini_sources(home: Path, root: Path) -> dict[str, tuple[str, Path]]:
    summary = home / "conversation_summaries.db"
    if not summary.is_file():
        return {}
    sources = {}
    folder = (home / "conversations").resolve()
    with closing(_read_only(summary)) as db:
        for uid, workspaces, steps in db.execute(
            "SELECT conversation_id, workspace_uris, step_count FROM conversation_summaries"
        ):
            if not _same_workspace(workspaces, root):
                continue
            try:
                if str(UUID(str(uid))) != uid:
                    continue
            except ValueError:
                continue
            path = folder / (uid + ".db")
            if not path.is_file() or path.resolve().parent != folder or path.is_symlink():
                continue
            wal = path.with_name(path.name + "-wal")
            stamp = wal.stat().st_mtime_ns if wal.exists() else 0
            sources[uid] = (f"{steps}:{path.stat().st_mtime_ns}:{stamp}", path)
    return sources


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        b = buf[pos]
        pos += 1
        value |= (b & 127) << shift
        if b < 128:
            return value, pos
    raise ValueError("invalid varint")


def _field(buf: bytes, number: int) -> bytes:
    """Select one length-delimited protobuf field. Never decode the whole blob."""
    pos = 0
    while pos < len(buf):
        tag, pos = _varint(buf, pos)
        wire = tag & 7
        if tag < 8:
            raise ValueError("invalid tag")
        if wire == 0:
            _, pos = _varint(buf, pos)
        elif wire == 2:
            size, pos = _varint(buf, pos)
            if size > len(buf) - pos:
                raise ValueError("invalid length")
            if tag >> 3 == number:
                return buf[pos:pos + size]
            pos += size
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        else:
            raise ValueError("unknown wire type")
    return b""


# Ignore tool arguments, metadata, planning, reasoning, system and context fields.
_VISIBLE = {14: ("user", (19, 2)), 15: ("assistant", (20, 1)), 132: ("tool", (140, 2, 1))}


def read_gemini(path: Path) -> Iterator[dict]:
    with closing(_read_only(path)) as db:
        for idx, step_type, data in db.execute(
            "SELECT idx,step_type,step_payload FROM steps WHERE step_type IN (14,15,132) "
            "AND length(step_payload) BETWEEN 1 AND 2097152 ORDER BY idx"
        ):
            kind, numbers = _VISIBLE[step_type]
            try:
                for number in numbers:
                    data = _field(data, number)
                text = data.decode("utf-8").strip()
            except (IndexError, ValueError, TypeError, AttributeError):
                continue
            if text and "\0" not in text:
                yield {"kind": kind, "ref": f"Gemini · {path.stem[:8]} · 步骤 {idx}", "text": text}
