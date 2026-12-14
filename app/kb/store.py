"""资料库：文件入库、简历全文、项目分块与 BM25 检索。"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

from .ingest import extract_text, looks_garbled

log = logging.getLogger(__name__)

_ALLOWED = {".pdf", ".docx", ".txt", ".md", ".markdown"}
_TOKEN_RE = re.compile(r"[a-zA-Z0-9\u4e00-\u9fff]+")


def _tokenize(text: str) -> list[str]:
    try:
        import jieba

        jieba.setLogLevel(logging.ERROR)
        raw = list(jieba.cut_for_search(text.lower()))
    except Exception:
        raw = _TOKEN_RE.findall(text.lower())
    tokens = []
    for tok in raw:
        tok = tok.strip()
        if not tok or len(tok) > 24:
            continue
        if not _TOKEN_RE.fullmatch(tok):
            continue
        tokens.append(tok)
    return tokens


class KBStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.text_dir = self.root / "extracted"
        self.index_path = self.root / "index.json"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.text_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.entries: list[dict] = []
        self._chunks: list[dict] = []
        self._tokens: list[list[str]] = []
        self._bm25 = None
        self._all_text = ""

    # ---------- 持久化 ----------
    def load(self) -> None:
        with self._lock:
            if self.index_path.exists():
                try:
                    self.entries = json.loads(self.index_path.read_text(encoding="utf-8"))
                except Exception:
                    self.entries = []
            self._rebuild()

    def _save_index(self) -> None:
        self.index_path.write_text(json.dumps(self.entries, ensure_ascii=False, indent=2), encoding="utf-8")

    def _text_path(self, entry: dict) -> Path:
        return self.text_dir / f"{entry['id']}.txt"

    def _file_path(self, entry: dict) -> Path:
        return self.files_dir / f"{entry['id']}{entry['ext']}"

    def _read_text(self, entry: dict) -> str:
        path = self._text_path(entry)
        cached = ""
        if path.exists():
            cached = path.read_text(encoding="utf-8", errors="ignore")
            if cached and not looks_garbled(cached):
                return cached
        src = self._file_path(entry)
        if not src.exists():
            return cached
        try:
            text = extract_text(src)
        except Exception as exc:
            log.warning("重新解析 %s 失败: %s", entry.get("name"), exc)
            return cached
        if text.strip():
            path.write_text(text, encoding="utf-8")
            return text
        return cached

    # ---------- 查询 ----------
    def list(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "id": e["id"],
                    "name": e.get("name", ""),
                    "ext": e.get("ext", ""),
                    "size": e.get("size", 0),
                    "chars": e.get("chars", 0),
                    "uploaded_at": e.get("uploaded_at", ""),
                    "is_resume": bool(e.get("is_resume")),
                    "side": e.get("side", ""),
                }
                for e in self.entries
            ]

    def resume_text(self) -> str:
        with self._lock:
            for e in self.entries:
                if e.get("is_resume"):
                    return self._read_text(e)
        return ""

    def resume_name(self) -> str:
        with self._lock:
            for e in self.entries:
                if e.get("is_resume"):
                    return e.get("name", "")
        return ""

    def preview(self, entry_id: str, limit: int = 6000) -> str:
        with self._lock:
            for e in self.entries:
                if e["id"] == entry_id:
                    return self._read_text(e)[:limit]
        raise KeyError("资料不存在")

    def selected_texts(self, entry_ids: list[str], limit_per: int = 1800) -> list[dict]:
        """按 ID 取资料文本，供双人模拟的候选人侧使用。"""
        ids = {str(x) for x in (entry_ids or [])}
        out = []
        with self._lock:
            for e in self.entries:
                if e["id"] in ids:
                    text = self._read_text(e).strip()
                    if text:
                        out.append({"id": e["id"], "name": e.get("name", ""), "text": text[:limit_per]})
        return out

    def keywords(self, limit: int = 25) -> list[str]:
        try:
            import jieba.analyse

            with self._lock:
                text = self._all_text
            if not text:
                return []
            tags = jieba.analyse.extract_tags(text, topK=limit)
            return [t for t in tags if len(t) >= 2][:limit]
        except Exception:
            return []

    def search(self, query: str, k: int = 4) -> list[dict]:
        with self._lock:
            if not self._chunks:
                return []
            tokens = _tokenize(query or "")
            if not tokens:
                return []
            scores: list[float] = []
            if self._bm25 is not None:
                try:
                    scores = [float(x) for x in self._bm25.get_scores(tokens)]
                except Exception:
                    scores = []
            if not scores or max(scores) <= 0:
                # 小语料或空索引时，退化为词重叠计数，保证简历只有 1 份也能检索
                qset = set(tokens)
                scores = [float(len(qset & set(chunk_tokens))) for chunk_tokens in self._tokens]
            ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
            out = []
            for idx in ranked:
                score = scores[idx]
                if score <= 0:
                    break
                chunk = self._chunks[idx]
                out.append({"source": chunk["source"], "text": chunk["text"], "score": round(score, 3)})
                if len(out) >= k:
                    break
            return out

    # ---------- 写入 ----------
    def add(self, filename: str, data: bytes, side: str = "") -> dict:
        name = Path(filename or "未命名").name
        ext = Path(name).suffix.lower()
        if ext not in _ALLOWED:
            raise ValueError(f"不支持的文件类型：{ext or '无扩展名'}（支持 PDF / DOCX / MD / TXT）")
        if len(data) > 20 * 1024 * 1024:
            raise ValueError("文件超过 20MB")

        entry_id = uuid.uuid4().hex[:10]
        ext_suffix = ".md" if ext == ".markdown" else ext
        tmp_path = self.files_dir / f"{entry_id}.tmp{ext_suffix}"
        tmp_path.write_bytes(data)
        text = extract_text(tmp_path)
        if len(text.strip()) < 20:
            tmp_path.unlink(missing_ok=True)
            raise ValueError("没有提取到文字，可能是扫描版 PDF 或空文件")

        final_path = self.files_dir / f"{entry_id}{ext_suffix}"
        tmp_path.replace(final_path)
        self._text_path({"id": entry_id}).write_text(text, encoding="utf-8")

        entry = {
            "id": entry_id,
            "name": name,
            "ext": ext_suffix,
            "size": len(data),
            "chars": len(text),
            "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "is_resume": False,
            "side": side if side in ("interviewer", "candidate") else "",
        }
        with self._lock:
            has_resume = any(e.get("is_resume") for e in self.entries)
            low = name.lower()
            if (
                entry["side"] != "candidate"
                and not has_resume
                and ("简历" in name or "resume" in low or "cv" == Path(name).stem.lower())
            ):
                entry["is_resume"] = True
            self.entries.append(entry)
            self._save_index()
            self._rebuild()
        return entry

    def set_resume(self, entry_id: str) -> None:
        with self._lock:
            if not any(e["id"] == entry_id for e in self.entries):
                raise KeyError("资料不存在")
            for e in self.entries:
                e["is_resume"] = e["id"] == entry_id
                if e["is_resume"]:
                    e["side"] = "interviewer"
            self._save_index()

    def delete(self, entry_id: str) -> None:
        with self._lock:
            keep = []
            removed = None
            for e in self.entries:
                if e["id"] == entry_id:
                    removed = e
                else:
                    keep.append(e)
            if removed is None:
                raise KeyError("资料不存在")
            self.entries = keep
            self._file_path(removed).unlink(missing_ok=True)
            self._text_path(removed).unlink(missing_ok=True)
            self._save_index()
            self._rebuild()

    def clear(self) -> int:
        """删除全部资料（文件、提取文本、索引）。"""
        with self._lock:
            count = len(self.entries)
            for entry in self.entries:
                self._file_path(entry).unlink(missing_ok=True)
                self._text_path(entry).unlink(missing_ok=True)
            for directory in (self.files_dir, self.text_dir):
                if directory.exists():
                    for item in directory.iterdir():
                        if item.is_file():
                            item.unlink(missing_ok=True)
            self.entries = []
            self._save_index()
            self._rebuild()
            return count

    # ---------- 索引 ----------
    def _rebuild(self) -> None:
        chunks: list[dict] = []
        texts: list[str] = []
        changed = False
        for entry in self.entries:
            text = self._read_text(entry)
            if not text.strip():
                continue
            if entry.get("chars") != len(text):
                entry["chars"] = len(text)
                changed = True
            texts.append(text)
            for piece in _split(text, size=450, overlap=60):
                chunks.append({"source": entry.get("name", ""), "text": piece})
                if len(chunks) >= 600:
                    break
            if len(chunks) >= 600:
                break

        self._chunks = chunks
        self._all_text = "\n".join(texts)[:20000]
        self._tokens = [_tokenize(c["text"]) for c in chunks]
        self._bm25 = None
        if chunks:
            try:
                from rank_bm25 import BM25Plus

                self._bm25 = BM25Plus(self._tokens)
            except Exception as exc:
                log.warning("BM25 构建失败: %s", exc)


def _split(text: str, size: int = 450, overlap: int = 60) -> list[str]:
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if len(cleaned) <= size:
        return [cleaned] if len(cleaned) >= 20 else []
    pieces = []
    start = 0
    step = max(1, size - overlap)
    while start < len(cleaned):
        piece = cleaned[start : start + size]
        if len(piece.strip()) >= 20:
            pieces.append(piece.strip())
        if start + size >= len(cleaned):
            break
        start += step
    return pieces
