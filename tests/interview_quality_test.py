"""Offline regression for focused interviews and historical review."""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import coverage_plan, dialog
from app.core.checks import answer_cautions, unsupported_numbers
from app.core.stages import annotate_refs
from app.kb import ideas
from app.llm import prompts
from app.web.review import annotate, turn_hash
from duel_interactive_test import FakeLLM, wait_until
from library_rag_test import make_engine

RESUME = "个人信息 PRIVATE\nTrain-Lab · 模型优化流程\n个人项目：方案迭代\n• 评测结果 综合指标\n实习经历\nOTHER"
REF = {"project": "trainlab", "section": "模型版本 v2 与 v3 对比", "source": "01-demo.md",
       "text": "PRIVATE_KB 验证样例 3,107 条，阈值 0.83。", "line": 4}


def test_coverage() -> None:
    scoped = coverage_plan.project_excerpt(RESUME)
    assert "优化流程" in scoped and "PRIVATE" not in scoped and "OTHER" not in scoped
    assert coverage_plan.classify("截断时哪个指标先变化？") == "stability"
    h = []
    for q in ["采样组数的统计口径是什么？", "为什么变了？", "当时怎么确认？"]:
        h.extend([{"role": "interviewer", "text": q}, {"role": "candidate", "text": "按批次汇总。"}])
    route = coverage_plan.plan(scoped, h, "事实核实", 4, [])
    assert route["switch"] and "宏平均" in route["question"]
    other = coverage_plan.plan(scoped, h, "事实核实", 4, [route["question"]])
    assert other["question"] and other["question"] != route["question"]
    assert not coverage_plan.plan("普通 Web 实习", h, "技术深挖", 4, [])["switch"]
    h[1]["text"] = h[3]["text"] = "我记不清了。"
    assert coverage_plan.plan(scoped, h[:4], "开放讨论", 3, [])["switch"]


def test_review() -> None:
    assert not unsupported_numbers("约 15GB，阈值 0.83", ["约 15 GB，≥0.83"])
    assert answer_cautions("参考策略用基座 + 当前 LoRA", [REF])
    assert not answer_cautions("参考策略用冻结基座，不是基座加当前 LoRA", [REF])
    assert answer_cautions("这个阈值是我自己定的", [REF])
    t = dict(question="阈值依据？", answer="3,107 条。", answer_by="ai", sources=[REF])
    raw_hash = turn_hash(t)
    history = [{"role": "reviewer", "text": "这 3,109 条怎么标注？"}]
    data = {"id": "demo", "review_turns": [t], "discussions": [{"index": 0, "history": history}]}
    with patch("app.web.review.changes.history", return_value=[]), patch("app.web.review.inbox.linked_proposals", return_value=[]):
        annotate(data)
    assert t["fingerprint"] == raw_hash and not t["unchecked"]
    assert "多阶段" in t["sources"][0]["stage"] and "stage" not in REF
    assert "3,109" in data["discussions"][0]["unchecked"]
    assert "3,109" in history[0]["text"]
    assert "stage" not in annotate_refs([dict(REF, project="backend")], "")[0]
    msgs = prompts.duel_candidate_messages("", [], t["question"], refs=[REF])
    assert "max_seq_len" in msgs[0]["content"] and "多阶段" in msgs[1]["content"]
    assert "具体数字我记不清了" not in msgs[0]["content"]
    llm = FakeLLM()
    dialog.reply(llm, t, history)
    assert "PRIVATE_KB" not in str(llm.calls)
    assert "不能作为既有事实" in str(llm.calls)


class FixedLLM(FakeLLM):
    def stream(self, messages, **kwargs):
        self.calls.append(messages)
        if "你是面试官" in messages[0]["content"]:
            yield "采样组数的统计口径是什么？"
        else:
            yield "组内奖励有差异。"

    def complete(self, messages, **kwargs):
        if "JSON" in messages[0]["content"]:
            return json.dumps({k: "核对 3,109 个样例" for k in dialog._KEYS}, ensure_ascii=False)
        return "检查 3,109 个样例。"


def test_batch() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(ideas, "IDEAS", Path(tmp) / "ideas.db"):
        engine = make_engine(Path(tmp))
        engine.llm = FixedLLM()
        engine.library.resume = lambda _: RESUME
        engine.library.search = lambda *a, **kw: [dict(REF)]
        try:
            engine.batch.start({"rounds": 4, "delay": 0, "coach": False})
            assert wait_until(lambda: engine.batch.state in {"done", "failed"}), engine.batch.status()
            state = engine.batch.status()
            assert state["state"] == "done", state
            for sid in state["sessions"]:
                turns = engine.session_detail(sid)["review_turns"]
                assert len(turns) == 4 and turns[-1]["question"] != turns[0]["question"]
            for messages in engine.llm.calls:
                user = messages[1]["content"]
                assert "OTHER" not in user and "个人信息 PRIVATE" not in user
                if "你是面试官" in messages[0]["content"]:
                    assert "PRIVATE_KB" not in user
            item = ideas.list_ideas()[0]
            assert "3,109" not in item["question"] and "待核" in item["related"]
        finally:
            engine.shutdown()


def main() -> None:
    test_coverage()
    test_review()
    test_batch()
    print("PASS focused interview, private sources, numeric drift and stage separation")


if __name__ == "__main__":
    main()
