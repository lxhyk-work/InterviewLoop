"""Targeted checks for shared-library retrieval and source provenance."""
from __future__ import annotations

import copy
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


class FakeLibrary:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def status(self) -> dict:
        return {
            "projects": [
                {"id": "trainlab", "name": "Train-Lab", "files": 2, "chunks": 8},
                {"id": "backend", "name": "Backend", "files": 1, "chunks": 3},
                {"id": "embodied", "name": "具身智能", "files": 1, "chunks": 4},
            ],
            "resumes": [
                {"id": "embodied", "name": "具身方向简历"},
                {"id": "posttraining", "name": "后训练方向简历"},
            ],
            "chunks": 15,
            "mode": "local",
            "warnings": [],
            "version": "fake",
        }

    def resume(self, resume_id: str) -> str:
        if resume_id == "posttraining":
            return "FORMAL_RESUME_SENTINEL：负责大模型后训练项目。"
        if resume_id == "embodied":
            return "FORMAL_EMBODIED_RESUME_SENTINEL：完成机器人项目。"
        return ""

    def search(self, query: str, project: str = "", history=None, k: int = 4) -> list[dict]:
        self.calls.append({"query": query, "project": project, "history": history, "k": k})
        return [
            {
                "project": project or "trainlab",
                "source": "docs/cache-design.md",
                "section": "缓存评估",
                "line": 18,
                "text": "PROJECT_RAG_SENTINEL：使用命中率、P95 延迟和回源比例评估缓存效果。",
                "score": 0.91,
            }
        ]


class FakeKB:
    def __init__(self) -> None:
        self.search_calls = 0
        self.selected_ids: list[str] = []

    def resume_text(self) -> str:
        return "STALE_UPLOAD_RESUME_SENTINEL：过期上传简历。"

    def resume_name(self) -> str:
        return "stale_resume.md"

    def search(self, query: str, k: int = 4) -> list[dict]:
        self.search_calls += 1
        return [
            {"source": "stale_resume.md", "text": "UPLOAD_RAG_SENTINEL：上传知识片段。", "score": 1.0}
        ]

    def list(self) -> list[dict]:
        return [{"id": "resume-id", "name": "stale_resume.md", "is_resume": True}]

    def selected_texts(self, entry_ids: list[str], limit_per: int = 1750) -> list[dict]:
        self.selected_ids = list(entry_ids)
        if not entry_ids:
            return []
        return [{"id": "selected", "name": "chosen.md", "text": "Selected project text."}]


def make_engine(root: Path, resume: str = "posttraining") -> Engine:
    cfg = copy.deepcopy(DEFAULTS)
    cfg["library"] = {"resume": resume, "project": "trainlab"}
    engine = Engine(cfg, EventBus(), FakeKB(), sessions_root=root / "sessions")
    engine.library = FakeLibrary()
    return engine


def test_formal_live_sources_and_uploaded_isolation() -> None:
    tmp = Path(tempfile.mkdtemp())
    engine = make_engine(tmp)
    captured: list[list[dict]] = []
    engine.session = Session(engine.sessions_root, mode="live")

    def fake_stream(messages, max_tokens=None, temperature=None, cancel=None):
        captured.append(messages)
        yield "我负责后训练项目，评估时关注命中率。[1]"

    engine.llm.stream = fake_stream  # type: ignore[assignment]
    engine.generate_answer("怎样评估缓存设计？", threading.Event())
    prompt = captured[0][1]["content"]
    assert "FORMAL_RESUME_SENTINEL" in prompt
    assert "PROJECT_RAG_SENTINEL" in prompt
    assert "STALE_UPLOAD_RESUME_SENTINEL" not in prompt
    assert "UPLOAD_RAG_SENTINEL" not in prompt
    assert engine.library.calls[-1]["project"] == "trainlab"
    assert engine.kb.search_calls == 0
    events = engine.bus.recent(limit=30)
    assert any(e.get("type") == "answer_done" for e in events), events
    event = next(e for e in events if e.get("type") == "answer_done")
    assert event["sources"][0]["line"] == 18
    saved = engine.session_detail(engine.session.id)
    assert saved["qa"][0]["sources"][0]["source"] == "docs/cache-design.md"

    # Explicit uploaded mode never queries the formal library.
    engine.cfg["library"]["resume"] = "uploaded"
    library_calls = len(engine.library.calls)
    refs = engine._retrieve_evidence("缓存设计", history=[])
    assert len(engine.library.calls) == library_calls
    assert refs[0]["source"] == "stale_resume.md"
    assert engine.kb.search_calls == 1
    engine.shutdown()


def test_mock_question_and_evaluation_use_evidence() -> None:
    tmp = Path(tempfile.mkdtemp())
    engine = make_engine(tmp)
    captured: list[list[dict]] = []

    def fake_complete(messages, max_tokens=None, temperature=None):
        captured.append(messages)
        if len(captured) == 1:
            return json.dumps([{"category": "项目深挖", "question": "缓存指标如何定义？", "focus": "指标口径"}], ensure_ascii=False)
        return json.dumps({
            "score": 82,
            "verdict": "有证据支撑，建议补充口径。",
            "strengths": ["引用了指标"],
            "improvements": ["说明统计窗口"],
            "better_answer": "我会关注命中率和回源比例。",
        }, ensure_ascii=False)

    engine.llm.complete = fake_complete  # type: ignore[assignment]
    prepared = engine.mock_prepare("后训练工程师", 5)
    assert prepared["resume_name"] == "后训练方向简历"
    assert "PROJECT_RAG_SENTINEL" in captured[0][1]["content"]
    evaluation = engine.mock_evaluate(
        "缓存指标如何定义？", "我看命中率、P95 延迟和回源比例。", "项目深挖"
    )
    assert "PROJECT_RAG_SENTINEL" in captured[1][1]["content"]
    assert evaluation["sources"][0]["source"] == "docs/cache-design.md"
    record = json.loads(engine.mock_session.mock_path.read_text(encoding="utf-8").strip())
    assert record["sources"][0]["line"] == 18
    engine.shutdown()


def test_duel_retrieves_per_question_only_for_candidate() -> None:
    tmp = Path(tempfile.mkdtemp())
    engine = make_engine(tmp)
    calls: list[tuple[str, str]] = []
    interviewer_questions = iter(["缓存如何评估？", "怎样定义回源比例？"])

    def fake_stream(messages, max_tokens=None, temperature=None, cancel=None):
        system = messages[0]["content"]
        user = messages[1]["content"]
        if "你是面试官" in system:
            assert "PROJECT_RAG_SENTINEL" not in user
            assert "STALE_UPLOAD_RESUME_SENTINEL" not in user
            calls.append(("interviewer", user))
            yield next(interviewer_questions)
        else:
            assert "PROJECT_RAG_SENTINEL" in user
            assert "FORMAL_RESUME_SENTINEL" in user
            calls.append(("candidate", user))
            yield "我关注命中率与回源比例。[1]"

    def fake_complete(messages, max_tokens=None, temperature=None):
        assert "PROJECT_RAG_SENTINEL" in messages[1]["content"]
        return "复盘完成。"

    engine.llm.stream = fake_stream  # type: ignore[assignment]
    engine.llm.complete = fake_complete  # type: ignore[assignment]
    result = engine.duel_start({
        "mode": "auto",
        "rounds": 2,
        "delay": 0,
        "coach": True,
        "default_dirs": True,
        "material_ids": ["resume-id"],
        "interviewer_paths": ["should-not-be-read"],
        "candidate_paths": ["should-not-be-read"],
    })
    assert result["resume_source"]["type"] == "library"
    assert engine.kb.selected_ids == []
    assert "formal" not in str(result["interviewer_files"]).lower()
    runner = engine.duel_runner
    assert runner is not None
    runner.join(timeout=6)
    assert not runner.is_alive()
    assert [role for role, _ in calls] == ["interviewer", "candidate", "interviewer", "candidate"]
    search_calls = engine.library.calls
    assert len(search_calls) == 2
    assert search_calls[1]["query"] == "怎样定义回源比例？"
    assert any(turn.get("role") == "candidate" for turn in search_calls[1]["history"])
    saved = engine.session_detail(result["session"])
    candidate_turns = [turn for turn in saved["duel"] if turn.get("role") == "candidate"]
    assert candidate_turns and candidate_turns[-1]["sources"][0]["source"] == "docs/cache-design.md"
    engine.shutdown()


def test_human_candidate_retrieves_after_answer_submission() -> None:
    tmp = Path(tempfile.mkdtemp())
    engine = make_engine(tmp)
    seen_interviewer: list[str] = []
    complete_prompts: list[list[dict]] = []

    def fake_stream(messages, max_tokens=None, temperature=None, cancel=None):
        prompt = messages[1]["content"]
        assert "PROJECT_RAG_SENTINEL" not in prompt
        seen_interviewer.append(prompt)
        yield "缓存效果如何评估？"

    def fake_complete(messages, max_tokens=None, temperature=None):
        complete_prompts.append(messages)
        return "复盘完成。"

    engine.llm.stream = fake_stream  # type: ignore[assignment]
    engine.llm.complete = fake_complete  # type: ignore[assignment]
    result = engine.duel_start({"mode": "candidate", "rounds": 1, "delay": 0, "coach": True})
    interactive = engine.interactive_duel
    assert interactive is not None
    first = interactive._thread
    assert first is not None
    first.join(timeout=3)
    assert interactive.phase == "user"
    before = len(engine.library.calls)
    engine.duel_submit("我看缓存命中率和回源比例。")
    second = interactive._thread
    assert second is not None
    second.join(timeout=5)
    assert len(engine.library.calls) == before + 1
    assert engine.library.calls[-1]["query"] == "缓存效果如何评估？"
    assert "PROJECT_RAG_SENTINEL" in complete_prompts[0][1]["content"]
    saved = engine.session_detail(result["session"])
    answer = next(turn for turn in saved["duel"] if turn.get("role") == "candidate")
    assert answer["sources"][0]["source"] == "docs/cache-design.md"
    assert seen_interviewer
    engine.shutdown()


def main() -> None:
    test_formal_live_sources_and_uploaded_isolation()
    print("  [OK] 正式/上传来源隔离，实时引用来源已保存")
    test_mock_question_and_evaluation_use_evidence()
    print("  [OK] 模拟出题与点评动态检索并保存来源")
    test_duel_retrieves_per_question_only_for_candidate()
    print("  [OK] 双人模拟按题取证，面试官无检索泄漏，教练和记录可见来源")
    test_human_candidate_retrieves_after_answer_submission()
    print("  [OK] 真人候选人提交后异步检索，来源仅交给复盘与记录")


if __name__ == "__main__":
    main()
