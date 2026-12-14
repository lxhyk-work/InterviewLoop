"""CLI 测试：材料隔离、场景解析、三种交互流程（假模型/假输入）。

运行： .venv\\Scripts\\python.exe tests\\cli_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.cli.flows import run_auto, run_user_candidate, run_user_interviewer  # noqa: E402
from app.cli.materials import build_materials, summary_lines  # noqa: E402
from app.cli.scenario import load_scenario  # noqa: E402
from app.cli.ui import UI  # noqa: E402
from app.llm import prompts  # noqa: E402

RESUME = "候选人甲，后端工程师，4 年经验。\n项目：推荐系统排序服务。\n"
PROJECT = "推荐系统项目材料\n项目材料专属词：冷启动标签召回。\nQPS 从 750 提升到 1650。\n"


class FakeUI(UI):
    def __init__(self, inputs: list[str]) -> None:
        super().__init__(color=False)
        self.inputs = list(inputs)
        self.outputs: list[tuple[str, str]] = []

    def info(self, text: str) -> None:
        self.outputs.append(("info", text))

    def success(self, text: str) -> None:
        self.outputs.append(("success", text))

    def error(self, text: str) -> None:
        self.outputs.append(("error", text))

    def panel(self, title: str, body: str) -> None:
        self.outputs.append((title, body))

    def rule(self, text: str = "") -> None:
        self.outputs.append(("rule", text))

    def stream(self, role: str, chunks) -> str:
        text = "".join(chunks)
        self.outputs.append((role, text))
        return text

    def ask(self, prompt: str) -> str:
        if not self.inputs:
            raise EOFError("没有更多测试输入")
        return self.inputs.pop(0)


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def stream(self, messages, max_tokens=None, temperature=None, cancel=None):
        system = str(messages[0].get("content", ""))
        user = str(messages[1].get("content", ""))
        self.calls.append({"system": system, "user": user})
        if "你是面试官" in system:
            yield "简历里这个排序服务，你具体负责哪一部分？"
        elif "你是候选人" in system:
            yield "我负责排序服务的缓存和召回，材料里 QPS 从 750 提升到 1650。"
        elif "你是面试教练" in system:
            yield "# 复盘\n候选人回答与材料基本一致。"
        else:
            yield "?"

    def complete(self, messages, max_tokens=None, temperature=None) -> str:
        return "".join(self.stream(messages))


def make_materials(tmp: Path):
    interviewer = tmp / "interviewer"
    candidate = tmp / "candidate"
    interviewer.mkdir(parents=True)
    candidate.mkdir(parents=True)
    (interviewer / "resume.md").write_text(RESUME, encoding="utf-8")
    (interviewer / "jd.txt").write_text("岗位职责：后端开发\n", encoding="utf-8")
    (interviewer / "bg.txt").write_text("补充背景：4 年后端经验\n", encoding="utf-8")
    (candidate / "project.md").write_text(PROJECT, encoding="utf-8")
    mat = build_materials([str(interviewer)], [str(candidate)])
    return mat, interviewer, candidate


def test_materials_and_prompts(tmp: Path) -> None:
    mat, interviewer, candidate = make_materials(tmp)
    assert "候选人甲" in mat.resume and "项目材料专属词" not in mat.resume
    assert "岗位职责" in mat.jd
    assert "4 年后端经验" in mat.bg
    strict = prompts.duel_interviewer_messages("简历", "", "", [], 1, 3, strictness=3)
    assert "压力面" in strict[0]["content"]
    assert date.today().isoformat() in strict[0]["content"], "面试官上下文应注入今天日期"
    banked = prompts.duel_interviewer_messages(
        "简历", "", "", [], 1, 3,
        preset_questions=["预设问题A"],
        avoid_questions=["最近问过的B"],
        focus_hint="性能优化",
    )
    assert "本场题库" in banked[1]["content"] and "预设问题A" in banked[1]["content"]
    assert "最近问过的B" in banked[1]["content"]
    assert "性能优化" in banked[0]["content"]
    assert "项目材料专属词" in mat.materials and "候选人甲" not in mat.materials
    assert mat.interviewer_files == ["bg.txt", "jd.txt", "resume.md"]
    assert mat.candidate_files == ["project.md"]
    summary = "\n".join(summary_lines(mat))
    assert "隔离" in summary

    interviewer_messages = prompts.duel_interviewer_messages(
        mat.resume, mat.bg, mat.jd, [], 1, 3
    )
    joined_i = "\n".join(m["content"] for m in interviewer_messages)
    assert "项目材料专属词" not in joined_i, "面试官提示词泄漏项目材料"

    candidate_messages = prompts.duel_candidate_messages(mat.materials, [], "介绍一下项目")
    joined_c = "\n".join(m["content"] for m in candidate_messages)
    assert "候选人甲" not in joined_c and "岗位职责" not in joined_c, "候选人提示词泄漏简历"
    print("  [OK] 材料分类与上下文隔离正确")


def test_scenario(tmp: Path) -> None:
    base = tmp / "scenarios"
    base.mkdir()
    (base / "interviewer").mkdir()
    (base / "candidate").mkdir()
    (base / "interviewer" / "resume.md").write_text(RESUME, encoding="utf-8")
    (base / "candidate" / "project.md").write_text(PROJECT, encoding="utf-8")
    path = base / "demo.json"
    path.write_text(
        json.dumps(
            {
                "name": "测试场景",
                "description": "demo",
                "persona": "直接追问",
                "rounds": 4,
                "role": "candidate",
                "interviewer_paths": ["interviewer"],
                "candidate_paths": ["candidate"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    scenario = load_scenario(str(path))
    assert scenario.name == "测试场景" and scenario.rounds == 4
    assert scenario.interviewer_paths == [str((base / "interviewer").resolve())]
    assert scenario.candidate_paths == [str((base / "candidate").resolve())]
    print("  [OK] 场景 JSON 与相对路径解析正确")


def test_user_candidate(tmp: Path) -> None:
    mat, _, _ = make_materials(tmp / "candidate_case")
    ui = FakeUI(["我负责排序服务和两级缓存。", "/end"])
    llm = FakeLLM()
    session = run_user_candidate(
        llm,
        ui,
        mat,
        max_rounds=2,
        coach=True,
        session_root=tmp / "sessions",
    )
    assert session.transcript_path.exists()
    turns = [
        json.loads(line)
        for line in session.transcript_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [t["role"] for t in turns] == ["interviewer", "candidate", "interviewer"], turns
    assert turns[1]["actor"] == "user"
    assert session.report_path.exists() and "复盘" in session.report_path.read_text(encoding="utf-8")
    interviewer_calls = [c for c in llm.calls if "你是面试官" in c["system"]]
    assert interviewer_calls and all("项目材料专属词" not in c["user"] for c in interviewer_calls)
    print("  [OK] 我当候选人：提问→作答→复盘，面试官上下文不含项目材料")


def test_user_interviewer(tmp: Path) -> None:
    mat, _, _ = make_materials(tmp / "interviewer_case")
    ui = FakeUI(["这个项目里你负责哪部分？", "/end"])
    llm = FakeLLM()
    session = run_user_interviewer(
        llm,
        ui,
        mat,
        max_rounds=2,
        coach=True,
        session_root=tmp / "sessions",
    )
    turns = [
        json.loads(line)
        for line in session.transcript_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert turns[0]["round"] == 0 and turns[0]["role"] == "candidate"
    assert any(t["role"] == "interviewer" and t["actor"] == "user" for t in turns)
    assert any(t["role"] == "candidate" and t["actor"] == "ai" for t in turns)
    candidate_calls = [c for c in llm.calls if "你是候选人" in c["system"]]
    assert candidate_calls and all("候选人甲" in c["user"] for c in candidate_calls)
    assert all("岗位职责" not in c["user"] for c in candidate_calls)
    print("  [OK] 我当面试官：AI 候选人看简历+项目材料，看不到面试官 BG/JD")


def test_auto(tmp: Path) -> None:
    mat, _, _ = make_materials(tmp / "auto_case")
    ui = FakeUI([])
    llm = FakeLLM()
    session = run_auto(
        llm,
        ui,
        mat,
        max_rounds=2,
        coach=True,
        delay=0,
        session_root=tmp / "sessions",
    )
    turns = [
        json.loads(line)
        for line in session.transcript_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(turns) == 4
    assert [t["role"] for t in turns] == ["interviewer", "candidate", "interviewer", "candidate"]
    assert session.report_path.exists()
    print("  [OK] 双 Agent 自动对练：2 轮问答 + 复盘")


def test_menu_helpers() -> None:
    from app.cli.__main__ import _choose_role, _split_paths

    assert _choose_role(FakeUI(["1"])) == "candidate"
    assert _choose_role(FakeUI(["2"])) == "interviewer"
    assert _choose_role(FakeUI(["3"])) == "auto"
    assert _choose_role(FakeUI(["0"])) == ""
    assert _split_paths("a; b") == ["a", "b"]
    print("  [OK] 菜单角色选择与路径分隔正常")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_materials_and_prompts(tmp / "materials")
        test_scenario(tmp)
        test_user_candidate(tmp)
        test_user_interviewer(tmp)
        test_auto(tmp)
        test_menu_helpers()
    print("CLI 测试全部通过。")


if __name__ == "__main__":
    main()
