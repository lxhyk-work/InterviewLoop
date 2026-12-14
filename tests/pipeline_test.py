"""答题 / 模拟面试 / 会话记录链路测试（用假模型，不需要 API Key）。

运行： .venv\\Scripts\\python.exe tests\\pipeline_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import DEFAULTS  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import Engine  # noqa: E402
from app.core.session import Session  # noqa: E402
from app.kb.store import KBStore  # noqa: E402


def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    kb = KBStore(tmp / "kb")
    kb.load()
    kb.add(
        "候选人丙-简历.md",
        (
            "候选人丙，后端工程师。\n"
            "项目：推荐系统排序服务，负责 Go 服务与 Redis 缓存，QPS 从 750 提升到 1650，P99 从 185ms 降到 48ms。\n"
        ).encode("utf-8"),
    )
    bus = EventBus()
    engine = Engine(DEFAULTS.copy(), bus, kb, sessions_root=tmp / "sessions")
    engine.session = Session(engine.sessions_root, mode="live")
    captured: list[dict] = []

    def fake_stream(messages, max_tokens=None, temperature=None, cancel=None):
        assert "QPS 从 750" in messages[1]["content"], "答题上下文没有带上简历"
        assert "介绍一下" in messages[1]["content"]
        for chunk in ["我负责推荐系统的排序服务，", "核心是用 Redis 做两级缓存、批量召回，", "把 QPS 从 750 提到 1650，P99 从 185ms 降到 48ms。", "【待补充：当时用的缓存过期策略】"]:
            if cancel is not None and cancel.is_set():
                return
            captured.append({"type": "chunk"})
            yield chunk

    engine.llm.stream = fake_stream  # type: ignore[assignment]
    engine.generate_answer("请介绍一下你负责的推荐系统项目", threading.Event())

    events = bus.recent(limit=50)
    types = [e.get("type") for e in events]
    assert "answer_start" in types and "answer_done" in types, types
    done = next(e for e in events if e.get("type") == "answer_done")
    assert "1650" in done["text"]
    assert done["supplement"] == ["当时用的缓存过期策略"], done["supplement"]
    assert any(e.get("type") == "answer_delta" for e in events)
    print("  [OK] 流式作答：start/delta/done 事件齐全，资料注入正确，待补充已解析")

    qa_path = engine.session.qa_path
    assert qa_path.exists()
    qa = [json.loads(x) for x in qa_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(qa) == 1 and "QPS 从 750 提到 1650" in qa[0]["answer"]
    print("  [OK] 问答已写入会话 qa.jsonl")

    # 取消路径
    cancel = threading.Event()
    cancel.set()
    engine.generate_answer("这个问题应该被取消", cancel)
    last_types = [e.get("type") for e in bus.recent(limit=20)]
    assert "answer_cancelled" in last_types, last_types
    print("  [OK] 取消流式作答正常")

    engine.llm.complete = lambda messages, max_tokens=None, temperature=None: json.dumps(  # type: ignore[assignment]
        [
            {"category": "项目深挖", "question": "排序服务怎么做的缓存？", "focus": "缓存一致性"},
            {"category": "技术基础", "question": "Redis 和本地缓存怎么选？", "focus": "选型"},
        ],
        ensure_ascii=False,
    )
    prepared = engine.mock_prepare("后端工程师，推荐系统方向", 6)
    assert prepared["questions"][0]["question"] == "排序服务怎么做的缓存？"
    assert prepared["session_id"] == engine.mock_session.id
    print("  [OK] 模拟出题：JSON 解析与会话创建正常")

    engine.llm.complete = lambda messages, max_tokens=None, temperature=None: json.dumps(  # type: ignore[assignment]
        {
            "score": 78,
            "verdict": "结构清楚，细节略少",
            "strengths": ["有量化结果"],
            "improvements": ["补充缓存一致性方案"],
            "better_answer": "我负责排序服务，使用两级缓存……",
        },
        ensure_ascii=False,
    )
    evaluation = engine.mock_evaluate(
        "排序服务怎么做的缓存？",
        "用 Redis 做缓存，QPS 提升明显",
        "项目深挖",
        depth=1,
        thread=[{"question": "先讲讲你的项目", "answer": "我负责排序服务"}],
    )
    assert evaluation["score"] == 78
    mock_lines = engine.mock_session.mock_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(mock_lines) == 1
    record = json.loads(mock_lines[0])
    assert record["depth"] == 1
    print("  [OK] 单题点评：解析、落盘、追问深度正常")

    engine.llm.complete = lambda messages, max_tokens=None, temperature=None: json.dumps(  # type: ignore[assignment]
        {"question": "热点 key 的过期时间怎么定的？", "focus": "缓存一致性"},
        ensure_ascii=False,
    )
    follow = engine.mock_followup(
        [{"question": "排序服务怎么做的缓存？", "answer": "用 Redis 做缓存，QPS 提升明显"}],
        category="项目深挖",
    )
    assert follow["round"] == 1
    assert follow["question"].endswith("？")
    assert follow["category"].endswith("追问1")
    print("  [OK] 连续追问：按链生成第 1 层追问")

    engine.llm.complete = lambda messages, max_tokens=None, temperature=None: "# 总结报告\n总体不错。"  # type: ignore[assignment]
    report = engine.mock_report(
        [{"category": "项目深挖", "question": "排序服务怎么做的缓存？", "answer": "用 Redis", "score": 78, "verdict": "清楚"}],
        "后端",
    )
    assert Path(report["path"]).exists()
    assert "总结报告" in Path(report["path"]).read_text(encoding="utf-8")
    print("  [OK] 总结报告已保存到会话目录")

    markdown = engine.session.export_markdown()
    assert "实时问答" in markdown and "QPS" in markdown
    detail = engine.session_detail(engine.session.id)
    assert detail["qa"] and detail["transcripts"] == []
    print("  [OK] Markdown 导出与记录读取正常")

    sessions = engine.sessions()
    modes = {s["mode"] for s in sessions}
    assert "live" in modes and "mock" in modes
    print(f"  [OK] 会话列表：{len(sessions)} 条，模式 {modes}")

    engine.shutdown()
    print("作答/模拟/记录链路测试全部通过。")


if __name__ == "__main__":
    main()
