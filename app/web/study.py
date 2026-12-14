"""Self-assessment has a separate reveal step, and never ingests simulated answers."""
from __future__ import annotations

import secrets
from datetime import date
from threading import Lock

from fastapi import APIRouter, Body

from app.kb import study, recheck
from app.web.review import failure, turn_at, turn_hash


def study_routes(engine) -> APIRouter:
    router = APIRouter()
    attempts = {}
    lock = Lock()

    def inspect(sources: list, cache: dict | None = None) -> dict:
        root = getattr(engine.library, "root", None)
        if root is None:
            return {"changed": False, "blocked": False, "sources": sources, "version": ""}
        return recheck.compare(root, sources, cache)

    @router.post("/api/sessions/{sid}/study")
    def enqueue(sid: str, index: int = Body(..., ge=0), fingerprint: str = Body(...), project: str = Body(...)):
        try:
            turn = turn_at(engine, sid, index)
            if project not in ("backend", "trainlab", "embodied") or not str(turn.get("question") or "").strip():
                raise ValueError("请选择项目和题目")
            if fingerprint != turn_hash(turn):
                raise ValueError("原题已变化，请刷新记录")
            return {"ok": True, **study.enqueue(sid, index, turn, project)}
        except Exception as exc:
            return failure(exc)

    @router.get("/api/study")
    def cards(project: str = "", due_only: bool = True):
        try:
            items, cache = [], {}
            for card in study.snapshots(project):
                status = inspect(card.pop("sources"), cache)
                card["changed"] = status["changed"]
                if card["revised"]:
                    card["question"] = "依据更新后的项目记录，你会如何解释结论和适用条件？\n原题 · " + card["question"]
                if status["changed"] or not due_only or card["due"] <= date.today().isoformat():
                    items.append(card)
            return {"ok": True, "items": items}
        except Exception as exc:
            return failure(exc)

    @router.post("/api/study/{card_id}/changes")
    def changes(card_id: str):
        try:
            old = study.details(card_id)["sources"]
            status = inspect(old)
            return {"ok": True, "old": old, "new": status.pop("sources"), **status}
        except Exception as exc:
            return failure(exc)

    @router.post("/api/study/{card_id}/accept")
    def accept(card_id: str, version: str = Body(..., embed=True)):
        try:
            with lock:
                old = study.details(card_id)["sources"]
                status = inspect(old)
                if status["blocked"] or not status["changed"] or status["version"] != version:
                    raise ValueError("当前证据无法确认，请重新核对来源")
                study.accept_sources(card_id, old, status["sources"])
                attempts.pop(card_id, None)
            return {"ok": True}
        except Exception as exc:
            return failure(exc)

    @router.post("/api/study/{card_id}/reveal")
    def reveal(card_id: str, answer: str = Body("", max_length=8000), hint: bool = Body(False)):
        try:
            if not hint and not answer.strip():
                raise ValueError("请先独立回答，或选择先看提示")
            token = secrets.token_urlsafe(24)
            with lock:
                details = study.details(card_id)
                if inspect(details["sources"])["changed"]:
                    raise ValueError("资料有变动，请返回列表核对证据")
                # Revealing twice before submitting invalidates the previous answer.
                assisted = hint or card_id in attempts
                attempts[card_id] = (token, answer.strip(), assisted)
            return {"ok": True, "token": token, "assisted": assisted,
                    "sources": details["sources"], "attempts": details["attempts"], "versions": details["versions"]}
        except Exception as exc:
            return failure(exc)

    @router.post("/api/study/{card_id}/record")
    def record(card_id: str, token: str = Body(...), answer: str = Body(..., max_length=8000),
               passed: bool = Body(...)):
        try:
            with lock:
                current = attempts.get(card_id)
                if not current or current[0] != token:
                    raise ValueError("本次作答已提交或失效，请重新开始")
                if not current[2] and current[1] != answer.strip():
                    raise ValueError("查看依据后不能修改独答")
                if inspect(study.details(card_id)["sources"])["changed"]:
                    raise ValueError("资料已变化，请核对证据再复答")
                info = study.record(card_id, answer.strip(), "assisted" if current[2] else "user", passed)
                del attempts[card_id]
            return {"ok": True, "stage": info["stage"], "due": info["due"]}
        except Exception as exc:
            return failure(exc)

    return router
