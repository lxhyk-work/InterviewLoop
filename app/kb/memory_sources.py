from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
import json
import io
import os
from pathlib import Path
import re
import sqlite3
import stat

MAX_FILES = 300
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_SCAN_ENTRIES = 12_000
MAX_DEPTH = 10
MAX_LINE_CHARS = 16_384
MAX_CODEX_LINE_BYTES = 65_536
BLOCK_MAX_CHARS = 1_400
BLOCK_MAX_LINES = 45
MAX_BLOCKS_PER_FILE = 120

_ALLOWED_EXTS = frozenset({".md", ".py", ".sh", ".log", ".jsonl"})
_SKIP_DIRS = frozenset({
    "node_modules", "venv", "virtualenv", "site-packages", "dist-packages",
    "__pycache__", "__pypackages__", "vendor", "third_party", "bower_components",
    "build", "dist", "cache", "caches", "htmlcov", "wandb", "mlruns", "eggs",
    "checkpoints", "checkpoint", "ckpt", "ckpts", "weights", "saved_models",
    "model_weights", "secrets", "secret", "credentials", "creds", "certs", "keys",
})
_SKIP_DIR_PREFIXES = ("checkpoint-", "checkpoint_", "ckpt-", "ckpt_")
_SKIP_NAME_TOKENS = frozenset({
    "secret", "secrets", "credential", "credentials", "cred", "creds",
    "passwd", "password", "passwords", "token", "tokens", "apikey",
    "private", "privkey", "keystore", "vault", "dotenv", "env",
    "config", "configs", "cfg", "setting", "settings", "cert", "certs", "key", "keys",
})
_CONTEXT_PREFIXES = (
    "<environment_context", "<instructions", "<user_instructions",
    "<system_instructions", "<developer_instructions", "<permissions",
    "<collaboration_mode", "<app-context", "<context",
    "# agents.md instructions", "agents.md instructions",
)
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_REPARSE_TAGS = frozenset({
    0,
    getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
    getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
})
_TOKEN_RE = re.compile(r"[^a-z0-9]+")
_MD_HEAD_RE = re.compile(r"^#{1,6}\s")
_CODE_DEF_RE = re.compile(r"^(?:async\s+def|def|class|function)\s+")


def _is_link_or_junction(path: Path, st: os.stat_result | None = None) -> bool:
    try:
        st = os.lstat(path) if st is None else st
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    if _REPARSE_ATTR and (getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
        return getattr(st, "st_reparse_tag", 0) in _REPARSE_TAGS
    return False


def _canonical(path: str | Path) -> Path | None:
    s = str(path).strip()
    if s.startswith("\\\\?\\"):
        s = s[4:]
    if not s:
        return None
    try:
        return Path(os.path.normcase(str(Path(s).resolve())))
    except (OSError, ValueError):
        return None


def _is_under(candidate: str | Path, base_canon: Path, *, require_abs: bool = True) -> bool:
    s = str(candidate).strip()
    if s.startswith("\\\\?\\"):
        s = s[4:]
    if not s or (require_abs and not Path(s).is_absolute()):
        return False
    cand = _canonical(s)
    return cand is not None and cand.is_relative_to(base_canon)


def _safe_contained_file(base: Path, target: Path) -> Path | None:
    try:
        base_res = base.resolve()
    except OSError:
        return None
    base_canon = _canonical(base_res)
    if base_canon is None or not base_res.is_dir():
        return None
    cand = target if target.is_absolute() else (base_res / target)
    cand_canon = _canonical(cand)
    if cand_canon is None or cand_canon == base_canon or not cand_canon.is_relative_to(base_canon):
        return None
    stop = {
        os.path.normcase(os.path.normpath(os.path.abspath(str(base)))),
        os.path.normcase(str(base_res)),
    }
    cur = Path(os.path.normpath(os.path.abspath(str(cand))))
    while os.path.normcase(str(cur)) not in stop:
        if _is_link_or_junction(cur):
            return None
        if cur.parent == cur:
            return None
        cur = cur.parent
    try:
        res = cand.resolve()
        st = os.lstat(res)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or _is_link_or_junction(res, st):
        return None
    return res


def _iter_safe_lines(path: Path, max_bytes: int) -> Iterator[tuple[int, str | None]]:
    try:
        if path.suffix == ".zst":
            import zstandard
            fh = io.BufferedReader(zstandard.open(path, "rb"))
        else:
            fh = path.open("rb")
    except OSError:
        return
    with fh:
        lineno = 0
        while True:
            chunk = fh.readline(max_bytes + 1)
            if not chunk:
                break
            lineno += 1
            if len(chunk) > max_bytes:
                if not chunk.endswith(b"\n"):
                    while (rest := fh.readline(65_536)) and not rest.endswith(b"\n"):
                        pass
                yield lineno, None
                continue
            yield lineno, chunk.decode("utf-8", errors="replace")


def _is_skip_dir(name: str) -> bool:
    low = name.lower()
    return (
        not name
        or name.startswith(".")
        or low in _SKIP_DIRS
        or low.startswith(_SKIP_DIR_PREFIXES)
        or low.endswith((".egg-info", ".dist-info"))
    )


def _is_allowed_file(name: str) -> bool:
    if not name or name.startswith("."):
        return False
    low = name.lower()
    suffix = Path(low).suffix
    if suffix not in _ALLOWED_EXTS:
        return False
    stem = Path(low).stem
    if suffix == ".jsonl" and not re.search(r"metric|train[_-]?(?:log|stats|events|history)", stem):
        return False
    return not ({t for t in _TOKEN_RE.split(stem) if t} & _SKIP_NAME_TOKENS)


def _file_priority(rel: str, name: str) -> tuple[int, int, str]:
    low = name.lower()
    suffix = Path(low).suffix
    if low == "report.md":
        rank = 0
    elif low.startswith("train") and suffix in {".py", ".sh"}:
        rank = 1
    elif suffix == ".log" and low.startswith("train"):
        rank = 2
    elif suffix in {".log", ".jsonl"}:
        rank = 3
    elif suffix == ".md":
        rank = 4
    else:
        rank = 5
    return (rank, rel.count("/"), rel)


def file_sources(root: Path) -> dict[str, tuple[str, Path]]:
    try:
        root_res = Path(root).resolve()
    except OSError:
        return {}
    if not root_res.is_dir():
        return {}
    queue: deque[tuple[Path, int]] = deque([(root_res, 0)])
    found: list[tuple[tuple[int, int, str], str, str, Path]] = []
    scanned = 0
    while queue and scanned < MAX_SCAN_ENTRIES:
        cur, depth = queue.popleft()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: (e.name.lower(), e.name))
        except OSError:
            continue
        for entry in entries:
            scanned += 1
            if scanned > MAX_SCAN_ENTRIES:
                break
            epath = Path(entry.path)
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_link_or_junction(epath, st):
                continue
            if stat.S_ISDIR(st.st_mode):
                if depth < MAX_DEPTH and not _is_skip_dir(entry.name):
                    queue.append((epath, depth + 1))
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES or not _is_allowed_file(entry.name):
                continue
            rel = epath.relative_to(root_res).as_posix()
            found.append((_file_priority(rel, entry.name), rel, f"{st.st_mtime_ns}:{st.st_size}", epath))
    found.sort(key=lambda item: item[0])
    return {rel: (ver, path) for _, rel, ver, path in found[:MAX_FILES]}


def read_file(root: Path, path: Path) -> Iterable[dict]:
    try:
        root_res = Path(root).resolve()
    except OSError:
        return
    target = _safe_contained_file(root_res, Path(path))
    if target is None:
        return
    rel_parts = target.relative_to(root_res).parts
    if not _is_allowed_file(target.name) or any(_is_skip_dir(p) for p in rel_parts[:-1]):
        return
    try:
        st = os.lstat(target)
        if st.st_size <= 0 or st.st_size > MAX_FILE_BYTES:
            return
        with target.open("rb") as fh:
            if b"\x00" in fh.read(4096):
                return
    except OSError:
        return
    rel = target.relative_to(root_res).as_posix()
    suffix = target.suffix.lower()
    kind = "report" if suffix == ".md" else ("log" if suffix in {".log", ".jsonl"} else "code")
    buf: list[tuple[int, str]] = []
    buf_chars = yielded = 0

    def flush() -> dict | None:
        nonlocal buf, buf_chars, yielded
        while buf and not buf[0][1].strip():
            buf.pop(0)
        while buf and not buf[-1][1].strip():
            buf.pop()
        if not buf:
            buf_chars = 0
            return None
        s_no, e_no = buf[0][0], buf[-1][0]
        text = "\n".join(line for _, line in buf)
        buf, buf_chars = [], 0
        yielded += 1
        ref = f"{rel}:{s_no}" if s_no == e_no else f"{rel}:{s_no}-{e_no}"
        return {"kind": kind, "ref": ref, "text": text}

    for lineno, raw in _iter_safe_lines(target, MAX_LINE_CHARS):
        if yielded >= MAX_BLOCKS_PER_FILE:
            break
        if raw is None:
            if (rec := flush()) is not None:
                yield rec
            continue
        line = raw.rstrip("\r\n")
        split_before = (
            (kind == "report" and bool(_MD_HEAD_RE.match(line)) and bool(buf))
            or (kind == "code" and bool(_CODE_DEF_RE.match(line)) and (len(buf) >= 8 or buf_chars >= 400))
        )
        if split_before or (buf and (len(buf) >= BLOCK_MAX_LINES or buf_chars + len(line) + 1 > BLOCK_MAX_CHARS)):
            if (rec := flush()) is not None:
                yield rec
                if yielded >= MAX_BLOCKS_PER_FILE:
                    break
        if not buf and not line.strip():
            continue
        buf.append((lineno, line))
        buf_chars += len(line) + 1
    if yielded < MAX_BLOCKS_PER_FILE and (rec := flush()) is not None:
        yield rec


def _codex_rollout_file(home_res: Path, path: Path) -> Path | None:
    path = Path(str(path).removeprefix("\\\\?\\"))
    cand = path if path.is_absolute() else (home_res / path)
    if cand.suffix == ".jsonl" and not cand.exists():
        cand = cand.with_suffix(".jsonl.zst")
    for sub in ("sessions", "archived_sessions"):
        base = home_res / sub
        if base.is_dir() and not _is_link_or_junction(base):
            ok = _safe_contained_file(base, cand)
            if ok is not None and ok.name.lower().endswith((".jsonl", ".jsonl.zst")):
                return ok
    return None


def codex_sources(home: Path, root: Path) -> dict[str, tuple[str, Path]]:
    try:
        home_res = Path(home).resolve()
    except OSError:
        return {}
    root_canon = _canonical(root)
    db_path = home_res / "state_5.sqlite"
    if root_canon is None or not home_res.is_dir() or not db_path.is_file() or _is_link_or_junction(db_path):
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=1.0)
        conn.execute("PRAGMA query_only = ON")
        rows = conn.execute(
            "SELECT id, rollout_path, cwd FROM threads WHERE rollout_path IS NOT NULL AND cwd IS NOT NULL"
        ).fetchall()
    except (sqlite3.Error, OSError):
        return {}
    finally:
        if conn is not None:
            conn.close()
    items: list[tuple[int, str, str, Path]] = []
    seen: set[str] = set()
    for _tid, rollout_raw, cwd_raw in rows:
        if not isinstance(rollout_raw, str) or not isinstance(cwd_raw, str):
            continue
        if not _is_under(cwd_raw, root_canon, require_abs=True):
            continue
        rpath = _codex_rollout_file(home_res, Path(rollout_raw))
        if rpath is None:
            continue
        rel = rpath.relative_to(home_res).as_posix()
        if rel in seen:
            continue
        try:
            st = os.lstat(rpath)
        except OSError:
            continue
        seen.add(rel)
        items.append((st.st_mtime_ns, rel, f"{st.st_mtime_ns}:{st.st_size}", rpath))
    items.sort(key=lambda x: (-x[0], x[1]))
    return {rel: (ver, path) for _, rel, ver, path in items[:MAX_FILES]}


def _extract_msg_text(role: str, content: object) -> str:
    allowed = {"input_text", "text"} if role == "user" else {"output_text", "text"}
    if isinstance(content, str):
        raw_parts = [content]
    elif isinstance(content, list):
        raw_parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") in allowed and isinstance(item.get("text"), str)
        ]
    else:
        return ""
    parts: list[str] = []
    for text in raw_parts:
        s = text.strip()
        if s and not (role == "user" and s.lower().startswith(_CONTEXT_PREFIXES)):
            parts.append(s)
    return "\n".join(parts)


def read_codex(home: Path, root: Path, path: Path) -> Iterable[dict]:
    try:
        home_res = Path(home).resolve()
    except OSError:
        return
    root_canon = _canonical(root)
    if root_canon is None or not home_res.is_dir():
        return
    rpath = _codex_rollout_file(home_res, Path(path))
    if rpath is None:
        return
    meta_ok = False
    short_id = ""
    for lineno, raw in _iter_safe_lines(rpath, MAX_CODEX_LINE_BYTES):
        if raw is None or not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        etype, payload = obj.get("type"), obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if etype == "session_meta":
            cwd = payload.get("cwd")
            if not isinstance(cwd, str) or not _is_under(cwd, root_canon, require_abs=True):
                return
            sid = str(payload.get("id") or rpath.stem).strip()
            short_id = (sid or rpath.stem)[:8]
            meta_ok = True
            continue
        if etype != "response_item":
            continue
        ptype = payload.get("type")
        rec: tuple[str, int, str] | None = None
        if ptype == "message":
            role = payload.get("role")
            if role == "user":
                if text := _extract_msg_text("user", payload.get("content")):
                    rec = ("user", lineno, text)
            elif role == "assistant" and payload.get("phase") == "final_answer":
                if text := _extract_msg_text("assistant", payload.get("content")):
                    rec = ("assistant", lineno, text)
        elif ptype == "function_call_output":
            out = payload.get("output")
            if isinstance(out, str) and out.strip():
                rec = ("tool", lineno, out.strip())
        if rec is None:
            continue
        if meta_ok:
            yield {"kind": rec[0], "ref": f"codex:{short_id}:{rec[1]}", "text": rec[2]}
