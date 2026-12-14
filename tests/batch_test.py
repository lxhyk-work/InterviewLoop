import json
import sys
import tempfile
import threading
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(TESTS_DIR.parent), str(TESTS_DIR)) if p not in sys.path]

import app.kb.ideas as ideas_mod
from duel_interactive_test import FakeLLM, make_engine, wait_until

class BatchLLM(FakeLLM):
    QUESTION = "请说明系统高可用架构设计"
    def __init__(self):
        super().__init__()
        self.lock, self.candidate_calls, self.leaks = threading.Lock(), 0, []
        self.blocked, self.release = threading.Event(), threading.Event()

    def stream(self, messages, **kwargs):
        sys_text = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        full_text = "\n".join(str(m.get("content", "")) for m in messages)
        if "你是候选人" in sys_text:
            with self.lock:
                self.candidate_calls += 1
                n = self.candidate_calls
            if n == 3:
                self.blocked.set()
                self.release.wait(10)
            yield f"候选人回答第{n}次"
            return
        if "项目材料专属词" in full_text:
            self.leaks.append(full_text)
        yield self.QUESTION

    def complete(self, messages, **kwargs):
        return json.dumps({
            "topic": "系统高可用架构", "objection": "峰值流量下可能出现主从延迟",
            "experiment": "执行双倍流量压测并记录分位耗时", "criterion": "P99延迟低于50ms且零错误",
            "revisit": "压测完成后复审", "question": self.QUESTION, "related": "限流降级与多活容灾",
        }, ensure_ascii=False)

def test_batch_pause_resume_and_summary():
    orig_ideas = ideas_mod.IDEAS
    with tempfile.TemporaryDirectory() as tmp:
        temp_ideas = Path(tmp) / "ideas.db"
        ideas_mod.IDEAS = temp_ideas
        engine, llm = None, BatchLLM()
        try:
            engine, project = make_engine(Path(tmp))
            engine.llm = llm
            engine.batch.start({"material_ids": [project["id"]], "rounds": 2, "coach": False, "delay": 0})
            assert llm.blocked.wait(10)
            engine.batch.pause()
            llm.release.set()
            assert wait_until(lambda: engine.batch.status()["state"] == "paused")
            engine.batch.resume()
            assert wait_until(lambda: engine.batch.status()["state"] == "done")
            status = engine.batch.status()
            sids = [s.get("sid", s.get("id")) if isinstance(s, dict) else s for s in status["sessions"]]
            assert len(sids) == 3 and len(set(sids)) == 3 and all(sids)
            assert llm.candidate_calls == 6 and not llm.leaks
            summary = status["summary"]
            assert len(summary) == 1 and llm.QUESTION in summary[0]["question"]
            origins = summary[0]["origins"]
            assert len(origins) == 6 and {o["sid"] for o in origins} == set(sids)
            assert len({(o["sid"], o["index"]) for o in origins}) == 6 and all(isinstance(o["index"], int) for o in origins)
            for sid in sids:
                turns = engine.session_detail(sid)["review_turns"]
                assert len(turns) >= 2 and all(t["answer_by"] == "ai" for t in turns)
        finally:
            llm.release.set()
            if engine is not None:
                engine.batch.stop()
                engine.shutdown()
            ideas_mod.IDEAS = orig_ideas


def main() -> None:
    test_batch_pause_resume_and_summary()


if __name__ == "__main__":
    main()
