"""会话记录：双通道 WAV、转写、问答、模拟练习与 Markdown 导出。"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from app.core.review import attach_review

_SAFE_ID = re.compile(r"^[0-9A-Za-z_-]+$")

CHANNEL_LABEL = {"loopback": "面试官", "mic": "我"}
MODE_LABEL = {"live": "实时辅助", "mock": "模拟练习", "duel": "双人模拟"}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clock() -> str:
    return datetime.now().strftime("%H:%M:%S")


class Session:
    def __init__(self, root: Path, mode: str = "live") -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        base = datetime.now().strftime("%Y%m%d-%H%M%S")
        sid = base
        n = 1
        while (root / sid).exists():
            n += 1
            sid = f"{base}-{n}"
        self.id = sid
        self.dir = root / sid
        self.dir.mkdir(parents=True, exist_ok=True)
        self.mode = mode
        self.started_at = _now_str()
        self.ended_at = ""
        self._lock = threading.RLock()
        self.transcript_path = self.dir / "transcript.jsonl"
        self.qa_path = self.dir / "qa.jsonl"
        self.mock_path = self.dir / "mock.jsonl"
        self.duel_path = self.dir / "duel.jsonl"
        self.report_path = self.dir / "report.md"
        self.audio_paths = {
            "loopback": self.dir / "loopback.wav",
            "mic": self.dir / "mic.wav",
        }
        self._save_meta()

    # ---------- 元信息 ----------
    def _save_meta(self) -> None:
        meta = {
            "id": self.id,
            "mode": self.mode,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }
        (self.dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def close(self) -> None:
        with self._lock:
            if not self.ended_at:
                self.ended_at = _now_str()
                self._save_meta()
        try:
            self.export_markdown()
        except Exception:
            pass

    # ---------- 追加记录 ----------
    def add_transcript(self, channel: str, text: str) -> dict:
        item = {"ts": _clock(), "channel": channel, "text": text}
        with self._lock:
            _append_jsonl(self.transcript_path, item)
        return item

    def add_qa(self, question: str, answer: str, supplement: list[str] | None = None) -> dict:
        item = {
            "evidence_id": uuid4().hex,
            "ts": _clock(),
            "question": question,
            "answer": answer,
            "supplement": supplement or [],
        }
        with self._lock:
            _append_jsonl(self.qa_path, item)
        return item

    def add_mock(self, item: dict) -> dict:
        record = {"ts": _clock(), **item}
        with self._lock:
            _append_jsonl(self.mock_path, record)
        return record

    def add_duel(self, role: str, text: str, round_no: int, actor: str = "ai") -> dict:
        record = {"ts": _clock(), "round": int(round_no), "role": role, "actor": actor, "text": text}
        if role == "candidate":
            record["evidence_id"] = uuid4().hex
        with self._lock:
            _append_jsonl(self.duel_path, record)
        return record

    def discussion(self, index: int, state: str, history: list[dict], idea_id: str = "") -> None:
        with self._lock:
            _append_jsonl(self.dir / "discussions.jsonl", {
                "index": index, "state": state, "history": history, "idea_id": idea_id,
            })

    def save_report(self, markdown: str) -> Path:
        with self._lock:
            self.report_path.write_text(markdown, encoding="utf-8")
        try:
            self.export_markdown()
        except Exception:
            pass
        return self.report_path

    # ---------- 导出 ----------
    def export_markdown(self) -> str:
        transcripts = _read_jsonl(self.transcript_path)
        qas = _read_jsonl(self.qa_path)
        mocks = _read_jsonl(self.mock_path)
        duels = _read_jsonl(self.duel_path)
        lines = [f"# 面试记录 · {self.id}", ""]
        lines.append(f"- 模式：{MODE_LABEL.get(self.mode, self.mode)}")
        lines.append(f"- 开始：{self.started_at}")
        if self.ended_at:
            lines.append(f"- 结束：{self.ended_at}")
        lines.append("")

        if transcripts:
            lines += ["## 对话转写", ""]
            for t in transcripts:
                label = CHANNEL_LABEL.get(t.get("channel", ""), t.get("channel", ""))
                lines.append(f"- `{t.get('ts', '')}` **{label}**：{t.get('text', '')}")
            lines.append("")

        if qas:
            lines += ["## 实时问答", ""]
            for i, qa in enumerate(qas, 1):
                lines += [f"### Q{i}. {qa.get('question', '')}", ""]
                lines += ["**作答稿**：", "", qa.get("answer", "") or "（无）", ""]
                supp = qa.get("supplement") or []
                if supp:
                    lines.append("**待补充**：")
                    for s in supp:
                        lines.append(f"- {s}")
                    lines.append("")

        if mocks:
            lines += ["## 模拟练习", ""]
            for i, m in enumerate(mocks, 1):
                depth = int(m.get("depth", 0) or 0)
                depth_tag = f"（追问 {depth}）" if depth else ""
                lines += [f"### {i}. [{m.get('category', '综合')}]{depth_tag} {m.get('question', '')}", ""]
                lines += [f"**我的回答**：{m.get('answer', '') or '（无）'}", ""]
                if m.get("score") is not None:
                    lines.append(f"**得分**：{m.get('score')} / 100")
                if m.get("verdict"):
                    lines.append(f"**点评**：{m.get('verdict')}")
                lines.append("")
                if m.get("strengths"):
                    lines.append("**优点**：" + "；".join(m["strengths"]))
                    lines.append("")
                if m.get("improvements"):
                    lines.append("**改进**：" + "；".join(m["improvements"]))
                    lines.append("")
                if m.get("better_answer"):
                    lines += ["**参考答法**：", "", m["better_answer"], ""]

        if duels:
            lines += ["## 双人模拟", ""]
            for d in duels:
                role = "面试官" if d.get("role") == "interviewer" else "候选人"
                actor = "我" if d.get("actor") == "user" else "AI"
                lines += [f"### 第 {d.get('round', '?')} 轮 · {role}（{actor}）", "", d.get("text", ""), ""]

        if self.report_path.exists():
            try:
                report_text = self.report_path.read_text(encoding="utf-8", errors="ignore").strip()
            except Exception:
                report_text = ""
            if report_text:
                lines += ["## 复盘报告", "", report_text, ""]

        markdown = "\n".join(lines).strip() + "\n"
        with self._lock:
            (self.dir / "transcript.md").write_text(markdown, encoding="utf-8")
        return markdown


def _append_jsonl(path: Path, item: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(item, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                out.append(item)
        except Exception:
            continue
    return out


def list_sessions(root: Path, limit: int = 200) -> list[dict]:
    root = Path(root)
    if not root.exists():
        return []
    items = []
    for d in root.iterdir():
        if not d.is_dir() or not _SAFE_ID.match(d.name):
            continue
        meta_path = d / "meta.json"
        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        transcripts = _read_jsonl(d / "transcript.jsonl")
        qas = _read_jsonl(d / "qa.jsonl")
        mocks = _read_jsonl(d / "mock.jsonl")
        duels = _read_jsonl(d / "duel.jsonl")
        first_q = ""
        for qa in qas:
            if qa.get("question"):
                first_q = qa["question"][:60]
                break
        items.append(
            {
                "id": d.name,
                "mode": meta.get("mode", "live"),
                "started_at": meta.get("started_at", ""),
                "ended_at": meta.get("ended_at", ""),
                "turns": len(transcripts),
                "qa": len(qas),
                "mock": len(mocks),
                "duel": len(duels),
                "first_question": first_q,
                "has_report": (d / "report.md").exists(),
                "mtime": d.stat().st_mtime,
                "audio": {
                    "loopback": (d / "loopback.wav").exists(),
                    "mic": (d / "mic.wav").exists(),
                },
            }
        )
    items.sort(key=lambda x: x.get("mtime", 0), reverse=True)
    return items[:limit]


def load_session(root: Path, sid: str) -> dict:
    if not _SAFE_ID.match(sid or ""):
        raise KeyError("非法会话 ID")
    d = Path(root) / sid
    if not d.is_dir():
        raise KeyError("会话不存在")
    meta = {}
    if (d / "meta.json").exists():
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    report = ""
    if (d / "report.md").exists():
        report = (d / "report.md").read_text(encoding="utf-8", errors="ignore")
    data = {
        "id": sid,
        "meta": meta,
        "transcripts": _read_jsonl(d / "transcript.jsonl"),
        "qa": _read_jsonl(d / "qa.jsonl"),
        "mock": _read_jsonl(d / "mock.jsonl"),
        "duel": _read_jsonl(d / "duel.jsonl"),
        "discussions": list({r["index"]: r for r in _read_jsonl(d / "discussions.jsonl")
                             if type(r.get("index")) is int}.values()),
        "report": report,
    }
    return attach_review(data, _read_jsonl(d / "evidence.jsonl"))


def _session_from_dir(directory: Path, mode: str, started_at: str, ended_at: str = "") -> Session:
    """重建一个只用于导出的 Session，避免复用运行中的文件句柄。"""
    session = Session.__new__(Session)
    session.id = directory.name
    session.dir = directory
    session.mode = mode
    session.started_at = started_at
    session.ended_at = ended_at
    session.transcript_path = directory / "transcript.jsonl"
    session.qa_path = directory / "qa.jsonl"
    session.mock_path = directory / "mock.jsonl"
    session.duel_path = directory / "duel.jsonl"
    session.report_path = directory / "report.md"
    session._lock = threading.RLock()
    return session


def session_markdown(root: Path, sid: str) -> str:
    """从 JSONL 重新生成单场 Markdown，并刷新 transcript.md。"""
    if not _SAFE_ID.match(sid or ""):
        raise KeyError("非法会话 ID")
    d = Path(root) / sid
    if not d.is_dir():
        raise KeyError("会话不存在")
    meta = {}
    if (d / "meta.json").exists():
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    session = _session_from_dir(
        d,
        meta.get("mode", "live"),
        meta.get("started_at", ""),
        meta.get("ended_at", ""),
    )
    return session.export_markdown()


def export_all_sessions(root: Path, export_root: Path) -> dict:
    """导出全部会话：每场一个 md，加索引和 zip。"""
    root = Path(root)
    export_root = Path(export_root)
    export_root.mkdir(parents=True, exist_ok=True)
    items = list_sessions(root, limit=5000)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = export_root / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    files: list[str] = []
    index_lines: list[str] = []
    for item in items:
        sid = item.get("id", "")
        mode = item.get("mode", "live")
        try:
            markdown = session_markdown(root, sid)
        except Exception:
            continue
        label = MODE_LABEL.get(mode, mode)
        filename = re.sub(r'[\\/:*?"<>|]', "_", f"{sid}-{label}") + ".md"
        (out_dir / filename).write_text(markdown, encoding="utf-8")
        files.append(filename)

        if mode == "mock":
            detail = f"{item.get('mock', 0)} 题"
        elif mode == "duel":
            detail = f"{item.get('duel', 0)} 轮对话"
        else:
            detail = f"{item.get('turns', 0)} 段转写 / {item.get('qa', 0)} 问答"
        if item.get("has_report"):
            detail += " · 含复盘"
        index_lines.append(f"- [{sid} · {label}]({filename}) — {detail}")

    index_text = (
        "# 面试记录导出\n\n"
        f"- 导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"- 记录数量：{len(files)}\n\n"
        + ("\n".join(index_lines) if index_lines else "暂无记录。")
        + "\n"
    )
    (out_dir / "00-索引.md").write_text(index_text, encoding="utf-8")

    return {
        "dir": str(out_dir),
        "batch": out_dir.name,
        "count": len(files),
        "files": files,
        "index_name": "00-索引.md",
        "index": str(out_dir / "00-索引.md"),
    }


def recent_interviewer_questions(root: Path, limit: int = 20) -> list[str]:
    """最近几场里面试官问过的问题，用来避免下一场原样重复。"""
    root = Path(root)
    if not root.exists():
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in list_sessions(root, limit=20):
        directory = root / item["id"]
        texts: list[str] = []
        for turn in _read_jsonl(directory / "duel.jsonl"):
            if turn.get("role") == "interviewer":
                texts.append(str(turn.get("text", "")))
        for mock in _read_jsonl(directory / "mock.jsonl"):
            texts.append(str(mock.get("question", "")))
        for text in texts:
            text = " ".join(text.split())[:160]
            key = re.sub(r"\s+", "", text)[:120]
            if len(text) < 4 or key in seen:
                continue
            seen.add(key)
            out.append(text)
            if len(out) >= limit:
                return out
    return out
