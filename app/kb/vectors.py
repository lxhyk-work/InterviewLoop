"""Local Chinese BGE embeddings. Network access is limited to explicit setup."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import tempfile
import threading
from contextlib import closing
from functools import lru_cache
from pathlib import Path

import numpy as np

from app.config import MODELS_DIR

MODEL = MODELS_DIR / "bge-small-zh-v1.5"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
FILES = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "onnx/model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
}
log = logging.getLogger(__name__)


def _valid(path: Path, digest: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def install() -> None:
    """Reproducible first-time setup, never invoked by a query."""
    from urllib.request import urlopen

    MODEL.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = MODEL / Path(name).name
        if _valid(target, digest):
            continue
        url = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}/{name}"
        with urlopen(url, timeout=90) as response:
            data = response.read(30_000_000)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"模型校验失败：{name}")
        with tempfile.NamedTemporaryFile(dir=MODEL, delete=False) as tmp:
            tmp.write(data)
        os.replace(tmp.name, target)


@lru_cache(maxsize=1)
def _encoder():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    if not all(_valid(MODEL / Path(f).name, digest) for f, digest in FILES.items()):
        raise ValueError("请运行 python -m app.kb.vectors 安装或修复本地模型")
    tokenizer = Tokenizer.from_file(str(MODEL / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(os.cpu_count() or 1, 4)
    session = ort.InferenceSession(str(MODEL / "model_quantized.onnx"), options,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


def _encode(texts: list[str]) -> np.ndarray:
    tokenizer, session = _encoder()
    rows = []
    for i in range(0, len(texts), 8):
        batch = tokenizer.encode_batch(texts[i:i + 8])
        ids = np.array([item.ids for item in batch], dtype=np.int64)
        inputs = {"input_ids": ids, "token_type_ids": np.zeros_like(ids),
                  "attention_mask": np.array([item.attention_mask for item in batch], dtype=np.int64)}
        cls = session.run(None, inputs)[0][:, 0, :]
        rows.append(cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-12))
    return np.vstack(rows)


class LocalVectors:
    """Cache content-addressed document vectors, never questions or raw documents."""

    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self._lock = threading.Lock()
        self.available = all((MODEL / Path(f).name).is_file() for f in FILES)

    def scores(self, query: str, texts: list[str]) -> list[float]:
        if not self.available or not texts:
            return []
        with self._lock:
            try:
                return self._scores(query, texts)
            except Exception as exc:
                log.warning("向量检索不可用，回退到关键词检索：%s", exc)
                self.available = False
                return []

    def _scores(self, query: str, texts: list[str]) -> list[float]:
        self.cache.mkdir(parents=True, exist_ok=True)
        keys = [hashlib.sha256((REVISION + text).encode()).digest() for text in texts]
        with closing(sqlite3.connect(self.cache / "vectors.sqlite3", timeout=10)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS vectors (hash BLOB PRIMARY KEY, vector BLOB NOT NULL)")
            values = {}
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                sql = "SELECT hash, vector FROM vectors WHERE hash IN (" + ",".join("?" * len(batch)) + ")"
                values.update((key, np.frombuffer(raw, np.float32)) for key, raw in db.execute(sql, batch)
                              if len(raw) == 512 * 4)
            missing = {key: text for key, text in zip(keys, texts) if key not in values}
            if missing:
                vectors = _encode(list(missing.values()))
                values.update(zip(missing, vectors))
                with db:
                    db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)",
                                   ((key, values[key].tobytes()) for key in missing))
        q = _encode(["为这个句子生成表示以用于检索相关文章：" + query])[0]
        return (np.stack([values[key] for key in keys]) @ q).tolist()


if __name__ == "__main__":
    install()
    _encoder()
    print("BGE 模型与分词器已校验，本地 CPU 推理就绪。")
