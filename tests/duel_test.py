"""双人模拟测试：上下文隔离、轮次、落盘与教练复盘（假模型）。

运行： .venv\\Scripts\\python.exe tests\\duel_test.py
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import DEFAULTS  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import Engine  # noqa: E402
from app.core.session import recent_interviewer_questions  # noqa: E402
from app.kb.store import KBStore  # noqa: E402

RESUME = (
    "候选人甲，后端开发工程师，本科计算机，4 年经验。\n"
    "工作在电商公司，负责推荐系统排序服务。\n"
    "技能：Go、Redis、Kafka、MySQL。\n"
)

PROJECT = (
    "推荐系统排序服务项目材料\n"
    "项目材料专属词：冷启动标签召回。\n"
    "背景：大促期间排序接口 P99 达到 185ms。\n"
    "方案：本地缓存 + Redis 两级缓存、批量召回聚合、热点 key 逻辑过期。\n"
    "结果：QPS 从 750 提升到 1650，P99 降到 48ms。\n"
    "故障降级：Redis 故障时降级到本地缓存并限流。\n"
)


def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    kb = KBStore(tmp / "kb")
    kb.load()
    kb.add("候选人甲-简历.md", RESUME.encode("utf-8"))
    project = kb.add("推荐系统项目材料.md", PROJECT.encode("utf-8"))
    assert not project["is_resume"]

    engine = Engine(DEFAULTS.copy(), EventBus(), kb, sessions_root=tmp / "sessions")
    captured: list[dict] = []

    def fake_stream(messages, max_tokens=None, temperature=None, cancel=None):
        system = str(messages[0].get("content", ""))
        user = str(messages[1].get("content", ""))
        captured.append({"system": system, "user": user})
        if "你是面试官" in system:
            yield "简历里这个推荐系统项目，你具体负责哪一部分？"
        elif "你是候选人" in system:
            yield "我负责排序服务的缓存和召回，材料里记录 QPS 从 750 提升到 1650，P99 降到 48ms。"
        else:
            yield "未知角色"

    engine.llm.stream = fake_stream  # type: ignore[assignment]
    engine.llm.complete = lambda messages, max_tokens=None, temperature=None: (  # type: ignore[assignment]
        "# 双人模拟复盘\n候选人回答与材料基本一致。"
    )

    result = engine.duel_start(
        {
            "material_ids": [project["id"]],
            "rounds": 2,
            "delay": 0,
            "coach": True,
            "bg": "内部背景专属词：目标推荐系统方向",
            "jd": "后端开发，推荐系统方向",
            "questions": ["请说明项目里的个人贡献", "指标口径怎么统计的"],
        }
    )
    session_id = result["session"]
    assert result["candidate_sees"] == ["推荐系统项目材料.md"]
    assert result["interviewer_sees"] == ["简历", "补充背景", "JD"]

    deadline = time.time() + 20
    status = engine.duel_status()
    while time.time() < deadline:
        status = engine.duel_status()
        if not status["running"] and status["phase"] == "done":
            break
        time.sleep(0.2)
    assert not status["running"] and status["phase"] == "done", status

    turns = engine.duel_turns
    assert len(turns) >= 4, turns
    assert turns[0]["role"] == "interviewer"
    assert turns[1]["role"] == "candidate"
    print(f"  [OK] 双人模拟完成 {len(turns)} 轮发言，面试官/候选人交替")

    interviewer_calls = [c for c in captured if "你是面试官" in c["system"]]
    candidate_calls = [c for c in captured if "你是候选人" in c["system"]]
    assert interviewer_calls and candidate_calls
    # 面试官不该看到项目材料；候选人可以看到自己的简历和项目材料，但看不到面试官的 BG/JD
    for call in interviewer_calls:
        assert "冷启动标签召回" not in call["user"], "面试官上下文泄漏了项目材料"
        assert "内部背景专属词" in call["user"], "面试官应能看到补充背景"
        assert "本场题库" in call["user"] and "个人贡献" in call["user"], "预设问题未注入"
    for call in candidate_calls:
        assert "候选人甲" in call["user"], "候选人应能看到自己的简历"
        assert "冷启动标签召回" in call["user"], "候选人应能看到项目材料"
        assert "内部背景专属词" not in call["user"], "候选人不应看到面试官背景"
    print("  [OK] 上下文隔离：面试官看不到项目材料，候选人看不到面试官 BG")
    recent = recent_interviewer_questions(engine.sessions_root, limit=20)
    assert any("负责哪一部分" in q or "个人贡献" in q for q in recent), recent
    print("  [OK] 最近提问可被下一场读取，用于避免重复")

    detail = engine.session_detail(session_id)
    assert len(detail["duel"]) == len(turns)
    assert "双人模拟复盘" in detail["report"]
    report_path = engine.sessions_root / session_id / "report.md"
    assert report_path.exists()
    print("  [OK] duel.jsonl 与教练复盘已落盘")

    markdown = (engine.sessions_root / session_id / "transcript.md").read_text(encoding="utf-8")
    assert "## 双人模拟" in markdown and "## 复盘报告" in markdown
    sessions = engine.sessions()
    duel_session = next(s for s in sessions if s["id"] == session_id)
    assert duel_session["mode"] == "duel" and duel_session["duel"] == len(turns)
    print("  [OK] Markdown 导出与记录列表包含对练内容")

    try:
        engine.duel_start({"material_ids": [], "extra_material": "", "rounds": 2})
    except ValueError as exc:
        assert "项目材料" in str(exc)
        print("  [OK] 没有候选人材料时会拒绝启动")
    else:
        raise AssertionError("缺少材料时不应启动")

    engine.shutdown()
    print("双人模拟测试全部通过。")


if __name__ == "__main__":
    main()
