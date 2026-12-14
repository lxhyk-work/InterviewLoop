from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any

from app.config import DATA_DIR
from app.kb.library import _file_lock, _is_link_or_reparse
from app.kb.locate import locate, managed_path

logger = logging.getLogger(__name__)

BACKUPS = DATA_DIR / "knowledge-changes"

_MAX_REPLACEMENT_LEN = 5000
_CHANGE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
_HEADING_RE = re.compile(r"^\s*#{1,6}(?:\s|$)")
_SETEXT_RE = re.compile(r"^[ \t]{0,3}(?:=+|-+)[ \t]*$")
_FENCE_RE = re.compile(r"^\s*(?:`{3,}|~{3,})")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_text(text: str) -> str:
    return " ".join(text.split()).casefold()


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _lock_path(library: Any) -> Path:
    cache_dir = Path(library.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / "knowledge-changes.lock"


def _ensure_backups_dir() -> Path:
    BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
    if _is_link_or_reparse(BACKUPS):
        raise ValueError("备份目录不能是链接")
    return BACKUPS


def validate_replacement(replacement: Any) -> str:
    if not isinstance(replacement, str):
        raise ValueError("请输入文字")
    cleaned = replacement.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not cleaned.strip() or "\x00" in cleaned:
        raise ValueError("段落不能为空")
    if len(cleaned) > _MAX_REPLACEMENT_LEN:
        raise ValueError(f"段落长度不能超过 {_MAX_REPLACEMENT_LEN} 字")
    if _BLANK_LINE_RE.search(cleaned):
        raise ValueError("一次仅能修改一个段落")
    for idx, line in enumerate(cleaned.split("\n")):
        if line.lstrip().startswith("|") or _HEADING_RE.match(line) or _FENCE_RE.match(line):
            raise ValueError("暂不支持标题、表格和代码块")
        if idx > 0 and _SETEXT_RE.match(line):
            raise ValueError("暂不支持标题、表格和代码块")
    return cleaned


def _write_private_file(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _save_backup(
    change_id: str,
    ref: dict[str, Any],
    before_sha: str,
    after_sha: str,
    question: str,
    old_paragraph: str,
    orig_bytes: bytes,
) -> tuple[Path, Path]:
    backups_dir = _ensure_backups_dir()
    orig_path = backups_dir / f"{change_id}.orig"
    meta_path = backups_dir / f"{change_id}.json"
    meta_bytes = json.dumps(
        {
            "change_id": change_id,
            "ref": dict(ref),
            "before_sha256": before_sha,
            "after_sha256": after_sha,
            "question": question,
            "old": old_paragraph,
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    created: list[Path] = []
    try:
        _write_private_file(orig_path, orig_bytes)
        created.append(orig_path)
        _write_private_file(meta_path, meta_bytes)
        created.append(meta_path)
    except Exception:
        for path in created:
            _unlink_quiet(path)
        raise
    return orig_path, meta_path


def _load_backup(change_id: str) -> tuple[dict[str, Any], bytes]:
    _ensure_backups_dir()
    meta_path = BACKUPS / f"{change_id}.json"
    orig_path = BACKUPS / f"{change_id}.orig"
    if not meta_path.exists() and not meta_path.is_symlink():
        raise FileNotFoundError(f"Backup not found for change_id: {change_id}")
    if not orig_path.exists() and not orig_path.is_symlink():
        raise FileNotFoundError(f"Backup payload not found for change_id: {change_id}")
    if _is_link_or_reparse(meta_path) or _is_link_or_reparse(orig_path):
        raise ValueError("Refusing to load symlinked backup file.")
    if not meta_path.is_file() or not orig_path.is_file():
        raise ValueError("Backup entry is not a regular file.")
    backups_root = BACKUPS.resolve()
    if meta_path.resolve().parent != backups_root or orig_path.resolve().parent != backups_root:
        raise ValueError("Backup path escapes backup directory.")

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Corrupted backup metadata.") from exc
    if not isinstance(meta, dict) or meta.get("change_id") != change_id:
        raise ValueError("Invalid backup metadata.")

    if not isinstance(meta.get("ref"), dict):
        raise ValueError("备份来源无效")
    before_sha = meta.get("before_sha256")
    after_sha = meta.get("after_sha256")
    if (
        not isinstance(before_sha, str)
        or not isinstance(after_sha, str)
        or not _SHA256_RE.fullmatch(before_sha)
        or not _SHA256_RE.fullmatch(after_sha)
        or before_sha == after_sha
    ):
        raise ValueError("Invalid backup hash metadata.")
    if not isinstance(meta.get("question"), str):
        raise ValueError("Invalid backup question metadata.")

    orig_bytes = orig_path.read_bytes()
    if _sha256_bytes(orig_bytes) != before_sha:
        raise ValueError("Backup payload hash mismatch.")
    return meta, orig_bytes


def _atomic_replace(
    root: Path,
    ref: dict[str, Any],
    target: Path,
    expected_current_sha: str,
    new_bytes: bytes,
) -> None:
    tmp_path: Path | None = None
    fd = -1
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".kb-change-",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, stat.S_IMODE(target.stat().st_mode))
        except OSError:
            pass

        # Revalidate managed path and current file hash immediately before
        # os.replace. Note: a narrow TOCTOU race remains if an external,
        # non-cooperating writer modifies the file between this check and
        # os.replace because OS replace is not compare-and-swap; cooperating
        # writers are serialized by _file_lock.
        final_path = Path(managed_path(root, ref))
        if final_path.resolve() != target.resolve():
            raise ValueError("Managed source path changed before commit.")
        if _sha256_bytes(final_path.read_bytes()) != expected_current_sha:
            raise ValueError("文件已变化，请重新审核")

        os.replace(tmp_path, final_path)
        tmp_path = None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            _unlink_quiet(tmp_path)


def _verify_search(library: Any, ref: dict, question: str, paragraph: str) -> bool:
    """Refresh and check the actual replacement instead of matching a shared prefix."""
    try:
        queries = (question, f"如何用项目记录说明{ref['section']}的依据与限制？{question}")
        for query in queries:
            hits = library.search(query, project=ref["project"], k=8)
            if not any(h.get("source") == ref["source"] and h.get("section") == ref["section"]
                       and _normalize_text(paragraph) in _normalize_text(h["text"]) for h in hits):
                return False
        return True
    except Exception:
        logger.warning("Post-commit search failed", exc_info=True)
        return False


def write_change(
    library: Any,
    ref: dict[str, Any],
    expected_hash: str,
    replacement: str,
    question: str,
) -> dict[str, Any]:
    if not isinstance(expected_hash, str) or not expected_hash.strip():
        raise ValueError("expected_hash must be a non-empty string.")
    if not isinstance(question, str):
        raise ValueError("question must be a string.")
    cleaned = validate_replacement(replacement)
    wanted_sha = expected_hash.strip().lower()

    with _file_lock(_lock_path(library)):
        located = locate(library.root, ref)
        target = Path(located["path"])
        before_sha = str(located["sha256"]).lower()
        old = located["old"]
        start = located["start"]
        end = located["end"]
        text = located["text"]
        bom = bool(located["bom"])
        newline = located.get("newline") or "\n"

        if before_sha != wanted_sha:
            raise ValueError("文件版本已变化，请重新核对")
        if not (isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= len(text)):
            raise ValueError("Invalid located paragraph span.")
        if text[start:end] != old:
            raise ValueError("Located paragraph text mismatch.")

        old_norm = old.replace("\r\n", "\n").replace("\r", "\n").strip()
        if cleaned.strip() == old_norm:
            raise ValueError("新旧段落一致")

        checked_path = Path(managed_path(library.root, ref))
        if checked_path.resolve() != target.resolve():
            raise ValueError("Located path does not match managed source path.")

        orig_bytes = target.read_bytes()
        if _sha256_bytes(orig_bytes) != before_sha:
            raise ValueError("读取期间文件发生变化")

        rendered = cleaned.replace("\n", newline)
        new_text = text[:start] + rendered + text[end:]
        new_bytes = new_text.encode("utf-8-sig" if bom else "utf-8")
        after_sha = _sha256_bytes(new_bytes)
        if after_sha == before_sha:
            raise ValueError("新旧段落一致")

        change_id = uuid.uuid4().hex
        orig_path, meta_path = _save_backup(
            change_id=change_id,
            ref=ref,
            before_sha=before_sha,
            after_sha=after_sha,
            question=question,
            old_paragraph=old,
            orig_bytes=orig_bytes,
        )
        try:
            _atomic_replace(library.root, ref, target, before_sha, new_bytes)
        except Exception:
            _unlink_quiet(orig_path)
            _unlink_quiet(meta_path)
            raise

    verified = _verify_search(library, ref, question, cleaned)
    return {
        "change_id": change_id,
        "sha256": after_sha,
        "verified": verified,
    }


def undo_change(library: Any, change_id: str) -> dict[str, Any]:
    if not isinstance(change_id, str) or not _CHANGE_ID_RE.fullmatch(change_id):
        raise ValueError("Invalid change_id format.")

    with _file_lock(_lock_path(library)):
        meta, orig_bytes = _load_backup(change_id)
        ref = meta["ref"]
        before_sha = meta["before_sha256"]
        after_sha = meta["after_sha256"]
        question = meta["question"]
        old_paragraph = meta.get("old")
        if not isinstance(old_paragraph, str):
            old_paragraph = str(ref.get("text") or "")

        target = Path(managed_path(library.root, ref))
        if not target.is_file():
            raise FileNotFoundError(f"Managed source document not found: {target}")
        if _sha256_bytes(target.read_bytes()) != after_sha:
            raise ValueError("写回后文件又被修改，已阻止恢复，避免覆盖新内容。")

        if (BACKUPS / f"{change_id}.undone").exists():
            raise ValueError("此修改已经恢复")
        _atomic_replace(library.root, ref, target, after_sha, orig_bytes)
        (BACKUPS / f"{change_id}.undone").touch()

    verified = _verify_search(library, ref, question, old_paragraph)
    return {
        "change_id": change_id,
        "sha256": before_sha,
        "verified": verified,
    }

def history(sid: str) -> list[dict]:
    """Only return labels and identifiers, never unrestricted file content."""
    if not BACKUPS.is_dir() or _is_link_or_reparse(BACKUPS):
        return []
    rows = []
    for path in BACKUPS.glob("*.json"):
        if not _CHANGE_ID_RE.fullmatch(path.stem) or _is_link_or_reparse(path):
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta["ref"].get("session") == sid and meta["change_id"] == path.stem:
                rows.append({"change_id": path.stem, "source": meta["ref"]["source"],
                             "section": meta["ref"]["section"], "ts": path.stat().st_mtime,
                             "undone": path.with_suffix(".undone").exists()})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return sorted(rows, key=lambda row: row["ts"], reverse=True)
