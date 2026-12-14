"""Keep exploratory dialogue separate from graded interview turns."""
from __future__ import annotations

from app.core import dialog
from app.kb import ideas


def project_for(turn: dict) -> str:
    projects = {r.get("project") for r in turn["sources"]
                if r.get("project") in ("backend", "embodied", "trainlab")}
    return next(iter(projects)) if len(projects) == 1 else "general"


def store_idea(llm, sid: str, index: int, turn: dict, history: list[dict]) -> dict:
    summary = dialog.summarize(llm, turn, history)
    return ideas.put(project_for(turn), sid, index, summary, history)


def explore_after(runner) -> None:
    """Pick one design dispute and save a checkpoint after each response."""
    sid = runner.session.id
    turns = runner.engine.session_detail(sid)["review_turns"]
    eligible = [(i, t) for i, t in enumerate(turns) if t["question"] and t["answer"]]
    if not eligible:
        return
    def priority(pair: tuple[int, dict]) -> int:
        text = pair[1]["question"] + pair[1]["answer"]
        return sum(s in text for s in ("为什么", "方案", "改进", "不足", "选择", "替代", "实验", "对照", "消融", "代价", "截断"))

    index, turn = max(eligible, key=priority)
    runner.phase = "discussing"
    runner.engine._publish_duel("双 AI 正在讨论一个技术分歧")
    history = dialog.auto_exchange(
        runner.engine.llm, turn, [], runner.stop_evt.is_set,
        lambda rows: runner.session.discussion(index, "auto", rows),
    )
    if not runner.stop_evt.is_set():
        result = store_idea(runner.engine.llm, sid, index, turn, history)
        runner.session.discussion(index, "auto", history, result["id"])
