"""User-initiated followups and controlled public research. No knowledge writes."""
from __future__ import annotations

from threading import Lock
from time import monotonic

from fastapi import APIRouter, Body

from app.core import dialog, methods
from app.core.explore import store_idea
from app.core.session import _append_jsonl
from app.kb import ideas, study
from app.web.review import failure, turn_at


def exploration_routes(engine) -> APIRouter:
    routes = APIRouter()
    papers = {}
    guard = Lock()
    last_search = -10.0

    @routes.post("/api/sessions/{sid}/explore")
    def explore(sid: str, index: int = Body(..., ge=0), action: str = Body(...),
                text: str = Body("", max_length=1200)):
        try:
            status = engine.duel_status()
            if status.get("running") and status.get("session") == sid:
                raise ValueError("请在面试结束后复盘本场讨论")
            data = engine.session_detail(sid)
            turn = data["review_turns"][index]
            previous = next((x for x in data["discussions"] if x["index"] == index), {})
            history = list(previous.get("history", []))
            if not turn["answer"] or not turn["question"]:
                raise ValueError("请选择已有完整问答的轮次")
            entry = {"index": index, "history": history, "state": "discussed"}
            if action == "reply":
                reply = dialog.reply(engine.llm, turn, history, text.strip())
                if text.strip():
                    history.append({"role": "user", "text": text.strip()})
                history.append({"role": "reviewer", "text": reply})
            elif action == "save" and history:
                entry["idea_id"] = store_idea(engine.llm, sid, index, turn, history)["id"]
            else:
                raise ValueError("请先展开讨论")
            _append_jsonl(engine.sessions_root / sid / "discussions.jsonl", entry)
            return {"ok": True, **entry, "unchecked": dialog.discussion_flags(turn, history)}
        except Exception as exc:
            return failure(exc)

    @routes.get("/api/ideas")
    def listing():
        return {"ok": True, "items": ideas.list_ideas()}

    @routes.get("/api/ideas/{idea_id}")
    def history(idea_id: str):
        try:
            item = ideas.get_idea(idea_id)
            sources = []
            for origin in item["origins"]:
                try:
                    turn = turn_at(engine, origin["sid"], origin["index"])
                except (ValueError, KeyError, FileNotFoundError):
                    continue
                sources.extend(turn.get("sources") or [])
            flags = dialog.discussion_flags({"sources": sources}, item["history"])
            return {"ok": True, **item, "unchecked": flags}
        except Exception as exc:
            return failure(exc)

    @routes.post("/api/ideas/{idea_id}/reply")
    def follow(idea_id: str, text: str = Body(..., embed=True, max_length=1200)):
        try:
            item = ideas.get_idea(idea_id)
            turn = turn_at(engine, item["sid"], item["index"])
            if not text.strip():
                raise ValueError("请输入反问或补充")
            result = dialog.reply(engine.llm, turn, item["history"], text)
            ideas.append(idea_id, text, result)
            return history(idea_id)
        except Exception as exc:
            return failure(exc)

    @routes.post("/api/ideas/{idea_id}/state")
    def state(idea_id: str, state: str = Body(..., embed=True)):
        try:
            ideas.set_state(idea_id, state)
            return {"ok": True}
        except Exception as exc:
            return failure(exc)

    @routes.post("/api/ideas/{idea_id}/study")
    def enqueue(idea_id: str, project: str = Body(..., embed=True)):
        try:
            if project not in ("backend", "embodied", "trainlab"):
                raise ValueError("请选择复习项目")
            item = ideas.get_idea(idea_id)
            turn = {"question": "待验证假设 · " + item["question"], "sources": []}
            return {"ok": True, **study.enqueue("idea-" + idea_id, 0, turn, project)}
        except Exception as exc:
            return failure(exc)

    @routes.post("/api/methods")
    def search(topic: str = Body(..., embed=True)):
        nonlocal last_search
        try:
            with guard:
                now = monotonic()
                if topic in papers and now - papers[topic][0] < 900:
                    return {"ok": True, **papers[topic][1]}
                if now - last_search < 3:
                    raise ValueError("请稍等三秒再查询")
                last_search = now
                paper = methods.lookup(topic)
                if paper["status"] == "found":
                    papers[topic] = (now, paper)
                return {"ok": True, **paper}
        except Exception as exc:
            return failure(exc)

    @routes.post("/api/methods/assess")
    def assess(topic: str = Body(...), url: str = Body(...)):
        try:
            paper = papers.get(topic)
            if not paper or paper[1]["url"] != url or monotonic() - paper[0] >= 900:
                raise ValueError("请先重新查找论文")
            return {"ok": True, "assessment": methods.assessment(engine.llm, paper[1])}
        except Exception as exc:
            return failure(exc)

    return routes
