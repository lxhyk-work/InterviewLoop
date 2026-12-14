import sys, tempfile
from pathlib import Path
TESTS_DIR = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS_DIR.parent), str(TESTS_DIR)]
from duel_interactive_test import FakeLLM, make_engine, wait_until

class DiscussionFakeLLM(FakeLLM):
    def __init__(self):
        super().__init__()
        self.in_discussion, self.discussion_calls, self.leaks = False, 0, []
    def complete(self, messages, max_tokens=None, temperature=None):
        if not self.in_discussion:
            return super().complete(messages, max_tokens=max_tokens, temperature=temperature)
        prompt = "\n".join(str(m.get("content", "")) if isinstance(m, dict) else str(m) for m in messages)
        leaked = [s for s in ("项目材料专属词", "BG_PRIVATE") if s in prompt]
        if leaked:
            self.leaks.extend(leaked)
            raise AssertionError(f"Leaked {leaked}")
        self.discussion_calls += 1
        return f"第{self.discussion_calls}个追问：这个方案的边界条件如何验证？"

def _turns(e): return e.duel_turns
def _wait_user(e, r): assert wait_until(lambda: (s := e.duel_status())["phase"] == "user" and s["round"] == r)

def test_discussion_flow() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, project = make_engine(Path(tmp))
        engine.llm = llm = DiscussionFakeLLM()
        try:
            engine.duel_start({"mode": "candidate", "material_ids": [project["id"]], "rounds": 4, "coach": False, "bg": "BG_PRIVATE", "strict_mock": False})
            for r, text in ((1, "第一轮回答"), (2, "第二轮回答")):
                _wait_user(engine, r)
                engine.duel_submit(text)
            _wait_user(engine, 3)
            llm.in_discussion = True
            engine.duel_submit("首答", action="discuss")
            assert wait_until(lambda: (s := engine.duel_status())["phase"] == "discussion" and any("第1个追问" in m.get("text", "") for m in (s.get("discussion") or [])))
            assert (st := engine.duel_status())["round"] == 3 and isinstance(st["discussion"], list) and all("role" in m and "text" in m for m in st["discussion"]) and sum("边界条件如何验证" in m["text"] for m in st["discussion"]) == 1
            for k in (2, 3):
                engine.duel_submit("反问")
                assert wait_until(lambda k=k: (s := engine.duel_status())["phase"] == "discussion" and any(f"第{k}个追问" in m.get("text", "") for m in (s.get("discussion") or [])))
            assert len(turns := _turns(engine)) == 6 and turns[-1]["text"] == "首答" and llm.discussion_calls == 3 and not llm.leaks
            llm.in_discussion = False
            engine.duel_submit("", action="resume")
            _wait_user(engine, 4)
            engine.duel_submit("第四轮回答")
            assert wait_until(lambda: not engine.duel_status()["running"])
            assert len(turns := _turns(engine)) == 8 and turns[5]["text"] == "首答" and turns[-1]["text"] == "第四轮回答" and all("反问" not in t["text"] and "边界条件如何验证" not in t["text"] for t in turns)
        finally:
            engine.shutdown()

def test_strict_mock_no_discuss() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        engine, project = make_engine(Path(tmp))
        engine.llm = DiscussionFakeLLM()
        try:
            engine.duel_start({"mode": "candidate", "material_ids": [project["id"]], "rounds": 2, "coach": False, "bg": "BG_PRIVATE", "strict_mock": True})
            _wait_user(engine, 1)
            try:
                engine.duel_submit("尝试讨论", action="discuss")
                raise AssertionError("strict_mock=True must reject action='discuss'")
            except ValueError:
                pass
            engine.duel_submit("稍后复盘回答", action="later")
            _wait_user(engine, 2)
            engine.duel_submit("第二轮回答")
            assert wait_until(lambda: not engine.duel_status()["running"])
            assert len(turns := _turns(engine)) == 4 and turns[1]["text"] == "稍后复盘回答"
            detail = engine.session_detail(engine.duel_session.id)
            assert detail["discussions"][0]["state"] == "later"
        finally:
            engine.shutdown()

def main() -> None:
    test_discussion_flow()
    test_strict_mock_no_discuss()
    print("OK: two counterquestions, return to next round, strict mode and bookmark")

if __name__ == "__main__":
    main()
