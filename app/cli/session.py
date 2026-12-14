"""CLI 会话记录：transcript.jsonl + transcript.md + report.md。"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from app.config import DATA_DIR

MODE_LABEL = {
    "candidate": "我当候选人",
    "interviewer": "我当面试官",
    "auto": "双 Agent 自动对练",
}

ACTOR_LABEL = {"ai": "AI", "user": "我"}


class CliSession:
    def __init__(
        self,
        mode: str,
        human_role: str = "",
        scenario: str = "",
        root: Path | None = None,
    ) -> None:
        root = Path(root) if root else (DATA_DIR / "cli_sessions")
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
        self.human_role = human_role
        self.scenario = scenario
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.ended_at = ""
        self.transcript_path = self.dir / "transcript.jsonl"
        self.report_path = self.dir / "report.md"
        self._lock = threading.RLock()
        self._save_meta()

    def _save_meta(self) -> None:
        meta = {
            "id": self.id,
            "mode": self.mode,
            "human_role": self.human_role,
            "scenario": self.scenario,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }
        (self.dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def add_turn(self, round_no: int, role: str, text: str, actor: str = "ai") -> dict:
        item = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "round": int(round_no),
            "role": role,
            "actor": actor,
            "text": text,
        }
        with self._lock:
            with self.transcript_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        return item

    def save_report(self, markdown: str) -> Path:
        with self._lock:
            self.report_path.write_text(markdown, encoding="utf-8")
        return self.report_path

    def close(self) -> str:
        with self._lock:
            if not self.ended_at:
                self.ended_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._save_meta()
            markdown = self.export_markdown()
            (self.dir / "transcript.md").write_text(markdown, encoding="utf-8")
            return markdown

    def export_markdown(self) -> str:
        turns = []
        if self.transcript_path.exists():
            for line in self.transcript_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line:
                    try:
                        turns.append(json.loads(line))
                    except Exception:
                        continue
        lines = [f"# CLI 面试记录 · {self.id}", ""]
        lines.append(f"- 模式：{MODE_LABEL.get(self.mode, self.mode)}")
        if self.scenario:
            lines.append(f"- 场景：{self.scenario}")
        lines.append(f"- 开始：{self.started_at}")
        if self.ended_at:
            lines.append(f"- 结束：{self.ended_at}")
        lines.append("")

        if turns:
            lines += ["## 对话", ""]
            last_round = None
            for turn in turns:
                round_no = int(turn.get("round", 0) or 0)
                if round_no != last_round:
                    label = "开场" if round_no == 0 else f"第 {round_no} 轮"
                    lines += [f"### {label}", ""]
                    last_round = round_no
                role = "面试官" if turn.get("role") == "interviewer" else "候选人"
                actor = ACTOR_LABEL.get(turn.get("actor", "ai"), turn.get("actor", ""))
                lines += [f"**{role}（{actor}）**：{turn.get('text', '')}", ""]

        if self.report_path.exists():
            report = self.report_path.read_text(encoding="utf-8", errors="ignore").strip()
            if report:
                lines += ["## 复盘报告", "", report, ""]

        return "\n".join(lines).strip() + "\n"
