"""Private project evidence, separate from interview prompts and the curated RAG."""
from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter
from pathlib import Path
from threading import Lock
from typing import Iterable

from app.config import DATA_DIR
from app.kb.memory_gemini import gemini_sources, read_gemini
from app.kb.memory_index import MemoryIndex
from app.kb.memory_sources import codex_sources, file_sources, read_codex, read_file

_ROOTS = {name: "projects/" + name for name in ("backend", "trainlab", "embodied")}
_LOCK = Lock()
_SECRET = re.compile(
    r"(?i)(?:api[-_ ]?key|password|passwd|access[-_ ]?token|refresh[-_ ]?token|"
    r"authorization|cookie|private[-_ ]?key|secret|密码|密钥|口令)\b|"
    r"(?:sk-|ghp_|github_pat_|AIza)[A-Za-z0-9_-]{12,}|bearer\s+\S+|"
    r"[\w.+-]+@[\w.-]+\.\w+|https?://[^/\s]+:[^/\s]+@"
)
_CONTEXT = re.compile(r"(?i)<(?:environment_context|system|developer|instructions|app-context|skills_instructions)"
                      r"|# AGENTS\.md instructions|BEGIN [A-Z ]*PRIVATE KEY|<\|im_start\|>")
_PATH = re.compile(r"(?i)(?:[a-z]:[\\/]+users[\\/]+|/home/|/Users/)[^/\s\\]+")
_METRIC = re.compile(r"(?i)\b(?:kept|step|epoch|eval|loss|pass@|reward|accuracy|metrics?|"
                     r"success_rate|throughput|error|exception|traceback|failed|f1|auc|"
                     r"precision|recall|samples?|train|seed|score|grpo|dapo|sft)\b|"
                     r"[\d.]+%|实验|成功率|准确率|保留率|有效组")
_RATIO = re.compile(r"(?<![\d/])(\d{1,5}/\d{1,5})(?![\d/])")
_KEPT = re.compile(r"\[RL step\s+(\d+/\d+)\][^\r\n]{0,320}?\bkept=\s*(\d+/\d+)")


def _clean(text: str) -> str:
    if _CONTEXT.search(text):
        return ""
    text = re.sub(r"\x1b\[[\d;]*[A-Za-z]", "", text)
    return _PATH.sub("~", "\n".join(
        line for line in text.splitlines() if len(line) <= 4096 and not _SECRET.search(line)
    )).strip()


def _records(items: Iterable[dict]) -> Iterable[dict]:
    for item in items:
        text = item["text"]
        if item["kind"] == "tool":
            # Don't mirror shell transcripts, tool arguments or environment dumps.
            if _CONTEXT.search(text):
                continue
            text = "\n".join(line for line in text.splitlines()
                             if len(line) <= 1200 and _METRIC.search(line))
        text = _clean(text)
        if not text:
            continue
        ref = _clean(item["ref"])[:160]
        if not ref:
            continue
        if item["kind"] in ("log", "tool"):
            rows = list(dict.fromkeys(_KEPT.findall(text)))
            for i in range(0, len(rows), 8):
                values = " · ".join(f"step {s} kept={r}" for s, r in rows[i:i+8])
                yield dict(kind=item["kind"], ref=ref, text="RL 有效组 / 采样组（日志摘录） " + values)
        yield dict(kind=item["kind"], ref=ref, text=text)


def _sources(home: Path, root: Path, warnings: list[str], history: bool) -> dict:
    gemini = home / ".gemini/antigravity"
    codex = home / ".codex"
    entries = {}
    for name, discover, reader in (
        ("Gemini", lambda: gemini_sources(gemini, root), read_gemini),
        ("Codex", lambda: codex_sources(codex, root), lambda p: read_codex(codex, root, p)),
        ("项目文件", lambda: file_sources(root), lambda p: read_file(root, p)),
    ):
        if name in ("Gemini", "Codex") and not history:
            continue
        try:
            sources = discover()
        except (OSError, sqlite3.Error, ValueError, ImportError):
            warnings.append(f"{name} 暂不可读，本轮已跳过。")
            continue
        if not sources:
            warnings.append(f"未找到与该项目目录匹配的{name}记录。")
        for ident, (version, path) in sources.items():
            entries[f"{name}:{ident}"] = ("1:" + version, reader, path)
    return entries


def _ratios(turn: dict, project: str) -> list[str]:
    question = str(turn.get("question", ""))
    direct = _RATIO.findall(question)
    if direct:
        return list(dict.fromkeys(direct))[:4]
    # For follow-ups such as "why did 18 become 12", use only matching denominators
    # in the recorded project citations. Never take free-form queries from HTTP.
    digits = set(re.findall(r"(?<![\d.@])\d+(?![\d.])", question))
    counts = Counter()
    for ref in turn.get("sources") or []:
        if ref.get("project") != project:
            continue
        for ratio in _RATIO.findall(str(ref.get("text", ""))):
            _, b = ratio.split("/")
            if b in digits or (not digits and "组" in question and int(b) > 8):
                counts[ratio] += 1
    return [x for x, _ in counts.most_common(4)]


def trace(turn: dict, project: str, *, home: Path | None = None, db: Path | None = None) -> dict:
    if project not in _ROOTS:
        raise ValueError("请选择已知项目")
    question = str(turn.get("question") or "").strip()[:500]
    if not question:
        raise ValueError("该轮没有可追溯的问题")
    # The explicit home parameter is for isolated offline fixtures only.
    if home is not None:
        root, history = home / _ROOTS[project], True
    else:
        override = os.environ.get("INTERVIEWLOOP_PROJECT_" + project.upper())
        root = Path(override).expanduser() if override else DATA_DIR / _ROOTS[project]
        history = os.environ.get("INTERVIEWLOOP_HISTORY") == "1"
        home = Path.home() if history else DATA_DIR
    warnings = [] if history else ["历史对话检索未启用，当前只查项目文件。"]
    with _LOCK:
        sources = _sources(home, root, warnings, history)
        index = MemoryIndex(db or DATA_DIR / "retrieval" / "memory.sqlite3")
        def read(key: str) -> Iterable[dict]:
            _, reader, path = sources[key]
            return _records(reader(path))
        stats = index.sync(project, {key: val[0] for key, val in sources.items()}, read)
        if stats["failed"]:
            warnings.append(f"有 {stats['failed']} 项读取失败，未作为依据。")
        hits = index.search(project, question, k=12)
        extra = []
        ratios = _ratios(turn, project)
        for ratio in ratios:
            matches = index.search(project, ratio, k=10)
            exact = [x for x in matches if x["kind"] in ("tool", "log")
                     and ratio in _RATIO.findall(x["text"])]
            if exact:
                extra.append(max(exact, key=lambda x: (
                    x["text"].startswith("RL 有效组"), "kept=" + ratio in x["text"],
                    x["score"])))
        # Bridge common Chinese questions and English identifiers in training scripts.
        if project == "trainlab" and re.search(r"有效组|组数|补采|非零梯度|梯度范数|组内奖励|分母", question):
            for query in ("groups_kept max rewards min rewards", "n_sample prompts_per_step max_attempts"):
                code = next((x for x in index.search(project, query, k=6)
                             if x["kind"] == "code" and query.split()[0] in x["text"]), None)
                if code:
                    extra.append(code)
        if re.search(r"为什么|取舍|当时|动机|讨论|考虑", question):
            user = next((x for x in hits if x["kind"] == "user"), None)
            if user:
                extra.append(user)
    output, visited = [], set()
    for hit in extra + hits:
        ref = hit["ref"]
        if ref in visited:
            continue
        visited.add(ref)
        output.append({k: hit[k] for k in ("kind", "ref", "text")})
        if len(output) == 7:
            break
    return {"ok": True, "stats": stats, "warnings": warnings, "hits": output}
