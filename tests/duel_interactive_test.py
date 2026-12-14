"""悬浮窗交互式对练：我当候选人 / 我当面试官（假模型）。

运行： .venv\\Scripts\\python.exe tests\\duel_interactive_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import DEFAULTS  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import DUEL_FALLBACK_QUESTION, Engine  # noqa: E402
from app.kb.store import KBStore  # noqa: E402

RESUME = "候选人甲，后端工程师，4 年经验。项目：推荐系统排序服务。\n"
PROJECT = "推荐系统项目材料\n项目材料专属词：冷启动标签召回。\nQPS 从 750 提升到 1650。\n"


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def stream(self, messages, max_tokens=None, temperature=None, cancel=None):
        system = str(messages[0].get("content", ""))
        user = str(messages[1].get("content", ""))
        self.calls.append({"system": system, "user": user})
        if "你是面试官" in system:
            yield "简历里这个排序项目，你具体负责哪一部分？"
        elif "你是候选人" in system:
            yield "我负责排序服务的缓存和召回，材料里 QPS 从 750 提升到 1650。"
        elif "你是面试教练" in system:
            yield "# 复盘\n回答与材料基本一致。"
        else:
            yield "?"

    def complete(self, messages, max_tokens=None, temperature=None) -> str:
        self.calls.append({"system": str(messages[0].get("content", "")), "user": str(messages[1].get("content", ""))})
        return "# 复盘\n候选人回答与材料基本一致，指标口径可以再具体。"


def wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def make_engine(tmp: Path):
    kb = KBStore(tmp / "kb")
    kb.load()
    kb.add("候选人甲-简历.md", RESUME.encode("utf-8"))
    project = kb.add("项目材料.md", PROJECT.encode("utf-8"))
    engine = Engine(DEFAULTS.copy(), EventBus(), kb, sessions_root=tmp / "sessions")
    return engine, project


def test_candidate_mode(tmp: Path) -> None:
    engine, project = make_engine(tmp)
    llm = FakeLLM()
    engine.llm = llm  # type: ignore[assignment]

    result = engine.duel_start(
        {
            "mode": "candidate",
            "material_ids": [project["id"]],
            "rounds": 2,
            "coach": True,
            "bg": "内部背景专属词：目标推荐系统",
        }
    )
    assert result["mode"] == "candidate"
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    status = engine.duel_status()
    assert status["mode"] == "candidate" and status["round"] == 1 and status["awaiting_user"]
    assert [t["role"] for t in engine.duel_turns] == ["interviewer"]

    engine.duel_submit("我负责排序服务和两级缓存。")
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    assert engine.duel_status()["round"] == 2
    engine.duel_submit("缓存一致性用先更新库再删缓存。")
    assert wait_until(lambda: not engine.duel_status()["running"], timeout=12), engine.duel_status()

    turns = engine.duel_turns
    assert [t["role"] for t in turns] == ["interviewer", "candidate", "interviewer", "candidate"]
    assert turns[1]["actor"] == "user" and turns[3]["actor"] == "user"
    assert turns[0]["actor"] == "ai"

    detail = engine.session_detail(result["session"])
    assert len(detail["duel"]) == 4
    assert (engine.sessions_root / result["session"] / "report.md").exists()
    interviewer_calls = [c for c in llm.calls if "你是面试官" in c["system"]]
    assert interviewer_calls and all("项目材料专属词" not in c["user"] for c in interviewer_calls)
    print("  [OK] 我当候选人：AI 提问→我答→追问→复盘，隔离正确")
    engine.shutdown()


def test_interviewer_mode(tmp: Path) -> None:
    engine, project = make_engine(tmp)
    llm = FakeLLM()
    engine.llm = llm  # type: ignore[assignment]

    result = engine.duel_start(
        {
            "mode": "interviewer",
            "material_ids": [project["id"]],
            "rounds": 1,
            "coach": True,
            "bg": "内部背景专属词",
        }
    )
    assert result["mode"] == "interviewer"
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    intro = engine.duel_turns[0]
    assert intro["role"] == "candidate" and intro["round"] == 0 and intro["actor"] == "ai"

    engine.duel_submit("这个项目里你负责哪部分？")
    assert wait_until(lambda: not engine.duel_status()["running"], timeout=12), engine.duel_status()
    turns = engine.duel_turns
    assert [t["role"] for t in turns] == ["candidate", "interviewer", "candidate"]
    assert turns[1]["actor"] == "user"
    assert turns[2]["actor"] == "ai"

    candidate_calls = [c for c in llm.calls if "你是候选人" in c["system"]]
    assert candidate_calls and all("候选人甲" in c["user"] for c in candidate_calls)
    assert all("内部背景专属词" not in c["user"] for c in candidate_calls)
    assert (engine.sessions_root / result["session"] / "report.md").exists()
    print("  [OK] 我当面试官：AI 候选人看简历+材料，看不到面试官背景")
    engine.shutdown()


def test_submit_guard(tmp: Path) -> None:
    engine, project = make_engine(tmp)
    engine.llm = FakeLLM()  # type: ignore[assignment]
    engine.duel_start(
        {"mode": "candidate", "material_ids": [project["id"]], "rounds": 2, "coach": False}
    )
    try:
        engine.duel_submit("抢答")
    except ValueError:
        pass
    else:
        raise AssertionError("AI 还没问完时不应允许提交")
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    engine.duel_stop()
    assert wait_until(lambda: not engine.duel_status()["running"], timeout=8)
    print("  [OK] 未轮到用户时拒绝提交，停止可正常收尾")
    engine.shutdown()


def test_scenario_paths(tmp: Path) -> None:
    scenario_dir = tmp / "scenario"
    interviewer = scenario_dir / "interviewer"
    candidate = scenario_dir / "candidate"
    interviewer.mkdir(parents=True)
    candidate.mkdir(parents=True)
    (interviewer / "resume.md").write_text("文件简历专属词：候选人乙，后端 5 年。" + chr(10), encoding="utf-8")
    (candidate / "project.md").write_text("文件项目专属词：订单履约平台。" + chr(10), encoding="utf-8")
    scenario_path = scenario_dir / "demo.json"
    scenario_path.write_text(
        json.dumps(
            {
                "name": "目录场景",
                "persona": "直接追问",
                "rounds": 1,
                "role": "candidate",
                "interviewer_paths": ["interviewer"],
                "candidate_paths": ["candidate"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    kb = KBStore(tmp / "empty_kb")
    kb.load()
    llm = FakeLLM()
    engine = Engine(DEFAULTS.copy(), EventBus(), kb, sessions_root=tmp / "sessions")
    engine.llm = llm  # type: ignore[assignment]
    result = engine.duel_start(
        {
            "mode": "candidate",
            "scenario": str(scenario_path),
            "rounds": 1,
            "coach": False,
        }
    )
    assert result["scenario"] == "目录场景"
    assert "resume.md" in result["interviewer_files"]
    assert "project.md" in result["candidate_files"]
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    interviewer_calls = [c for c in llm.calls if "你是面试官" in c["system"]]
    assert interviewer_calls and "文件简历专属词" in interviewer_calls[-1]["user"]
    assert all("文件项目专属词" not in c["user"] for c in interviewer_calls)
    engine.duel_stop()
    assert wait_until(lambda: not engine.duel_status()["running"], timeout=8)
    engine.shutdown()
    print("  [OK] 场景目录：面试官侧读到简历目录，候选人材料未泄漏")


class EndLLM:
    def stream(self, messages, max_tokens=None, temperature=None, cancel=None):
        system = str(messages[0].get("content", ""))
        if "你是面试官" in system:
            yield "[END]"
        else:
            yield "我负责排序服务。"

    def complete(self, messages, max_tokens=None, temperature=None) -> str:
        return "# 复盘"


def test_early_end_guard(tmp: Path) -> None:
    engine, project = make_engine(tmp)
    engine.llm = EndLLM()  # type: ignore[assignment]
    engine.duel_start(
        {"mode": "candidate", "material_ids": [project["id"]], "rounds": 4, "coach": False}
    )
    assert wait_until(lambda: engine.duel_status().get("phase") == "user"), engine.duel_status()
    assert engine.duel_turns[0]["text"] == DUEL_FALLBACK_QUESTION
    engine.duel_stop()
    assert wait_until(lambda: not engine.duel_status()["running"], timeout=8)
    engine.shutdown()
    print("  [OK] 未到最低轮数时 [END] 会被拦截并转成覆盖其它项目的问题")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        test_candidate_mode(base / "candidate_mode")
        test_interviewer_mode(base / "interviewer_mode")
        test_submit_guard(base / "guard")
        test_scenario_paths(base / "scenario_case")
        test_early_end_guard(base / "end_guard")
    print("交互式对练测试全部通过。")


if __name__ == "__main__":
    main()
