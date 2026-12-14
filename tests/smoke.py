"""不依赖音频设备与网络的冒烟测试。

运行： .venv\\Scripts\\python.exe tests\\smoke.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.audio.vad import EnergyVAD  # noqa: E402
from app.config import DEFAULTS, public_config  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import Engine, _parse_json_array, _parse_json_object  # noqa: E402
from app.kb.store import KBStore  # noqa: E402
from app.llm import prompts  # noqa: E402


def test_vad() -> None:
    sr = 16000
    vad = EnergyVAD(sr, block_ms=30, silence_ms=300, min_speech_ms=150, max_utterance_s=10)
    rng = np.random.default_rng(7)
    noise = lambda: (rng.normal(0, 0.0004, 480)).astype(np.float32)
    frames = [noise() for _ in range(17)]
    t = np.arange(480) / sr
    for i in range(33):
        frames.append((0.25 * np.sin(2 * np.pi * 220 * (i * 0.03 + t))).astype(np.float32))
    frames += [noise() for _ in range(30)]

    utterances = [out for out in (vad.push(f) for f in frames) if out is not None]
    assert utterances, "VAD 没有切出语音段"
    assert len(utterances[0]) >= sr * 0.8, f"语音段太短: {len(utterances[0])}"
    print(f"  [OK] VAD 切出 {len(utterances)} 段，首段 {len(utterances[0]) / sr:.2f}s")


def test_kb() -> None:
    resume = (
        "候选人甲 简历\n"
        "求职方向：后端开发工程师\n"
        "项目经历：\n"
        "1. 智能推荐系统：负责排序服务，使用 Go + Redis，QPS 从 750 提升到 1650，"
        "通过引入两级缓存和批量召回把 P99 延迟从 185ms 降到 48ms。\n"
        "2. 订单履约平台：负责库存扣减一致性，使用消息队列和本地消息表实现最终一致。\n"
        "技能：Go、Python、MySQL、Redis、Kafka、Kubernetes。"
    )
    project = (
        "面试准备笔记\n"
        "项目难点：推荐系统冷启动阶段的数据稀疏问题，采用标签召回 + 热度兜底。\n"
        "性能优化：接口批量聚合、缓存预热、慢查询治理。\n"
    )
    with tempfile.TemporaryDirectory() as td:
        kb = KBStore(Path(td))
        kb.load()
        assert kb.list() == []
        entry = kb.add("候选人甲-简历.md", resume.encode("utf-8"))
        assert entry["is_resume"], "文件名含简历应自动标记为简历"
        assert kb.resume_name() == "候选人甲-简历.md"
        kb.add("项目笔记.txt", project.encode("utf-8"))
        assert len(kb.list()) == 2

        refs = kb.search("推荐系统的排序优化", k=3)
        assert refs, "BM25 检索没有结果"
        assert any("推荐系统" in r["text"] for r in refs), refs
        assert kb.keywords(10), "关键词提取为空"
        assert "候选人甲" in kb.resume_text()

        first_id = entry["id"]
        kb.set_resume(kb.list()[1]["id"])
        assert kb.resume_name() == "项目笔记.txt"
        kb.delete(first_id)
        assert len(kb.list()) == 1
        assert kb.search("推荐系统冷启动和性能优化"), "删除后仍应能检索剩余资料"
        kb.add("追加材料.txt", "更多项目材料：推荐系统的召回与排序细节说明。".encode("utf-8"))
        assert len(kb.list()) == 2
        removed = kb.clear()
        assert removed == 2 and kb.list() == []
        assert kb.search("推荐系统") == [], "清空后不应还能检索到内容"
        assert not any(p.is_file() for p in (Path(td) / "files").glob("*"))
        print(f"  [OK] 资料库：入库/简历标记/BM25 检索/单删/清空 均正常（命中 {len(refs)} 条）")


def test_parsing_and_prompts() -> None:
    arr = _parse_json_array('```json\n[{"category":"项目","question":"讲一下排序优化"}]```')
    assert isinstance(arr, list) and arr[0]["question"] == "讲一下排序优化"
    obj = _parse_json_object('前缀 {"score": 82, "verdict": "还行"} 后缀')
    assert obj["score"] == 82

    msgs = prompts.live_answer_messages(
        "介绍一下你的推荐系统项目",
        "简历正文",
        [{"source": "简历", "text": "排序服务 QPS 1650"}],
        [{"question": "上一题", "answer": "上一答"}],
        max_chars=200,
    )
    assert msgs[0]["role"] == "system" and "200" in msgs[0]["content"]
    assert "QPS 1650" in msgs[1]["content"]
    assert prompts.question_gen_messages("简历", "JD", 10)
    follow = prompts.followup_messages(
        [{"question": "Q1", "answer": "A1"}], "简历", "JD", max_rounds=3
    )
    assert follow and "本链的第 1 个追问" in follow[1]["content"]
    evaluated = prompts.evaluate_messages(
        "Q2", "A2", "项目", "简历", [{"question": "Q1", "answer": "A1"}]
    )
    assert "Q1" in evaluated[1]["content"]
    print("  [OK] 提示词与 JSON 解析正常（含追问链）")


def test_question_heuristic() -> None:
    cfg = DEFAULTS.copy()
    engine = Engine(cfg, EventBus(), KBStore(Path(tempfile.mkdtemp())))
    try:
        yes = [
            "请介绍一下你的项目",
            "这个项目里你负责哪部分？",
            "为什么选择 Redis 而不是本地缓存",
            "你们团队是怎么做灰度发布的",
            "能说说遇到的最大难点吗",
        ]
        no = [
            "嗯",
            "好的",
            "我们团队主要负责电商中台",
            "接下来我先介绍一下公司",
            "谢谢",
        ]
        for text in yes:
            assert engine._is_question(text), f"应判定为问题: {text}"
        for text in no:
            assert not engine._is_question(text), f"不应判定为问题: {text}"
        print(f"  [OK] 问题识别：{len(yes)} 条问题全部命中，{len(no)} 条陈述/寒暄全部跳过")
    finally:
        engine.shutdown()


def test_config_public() -> None:
    cfg = DEFAULTS.copy()
    cfg["api"] = dict(cfg["api"], api_key="sk-abcdef123456")
    pub = public_config(cfg)
    assert pub["api"]["api_key"] == ""
    assert pub["api"]["api_key_set"] is True
    assert pub["api"]["api_key_masked"].endswith("3456")
    print("  [OK] 配置脱敏正常")


def main() -> None:
    print("冒烟测试")
    test_vad()
    test_kb()
    test_parsing_and_prompts()
    test_question_heuristic()
    test_config_public()
    print("全部通过。")


if __name__ == "__main__":
    main()
