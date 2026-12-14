"""Local review endpoints. Re-open the original turn before accepting edits."""
from __future__ import annotations

import hashlib
import json
import logging

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app.core.drafts import draft_for
from app.core import dialog
from app.core.checks import answer_cautions, unsupported_numbers
from app.core.stages import annotate_refs
from app.kb import inbox, changes
from app.kb.memory import trace

log = logging.getLogger(__name__)


def require_local(request: Request) -> None:
    if (request.url.hostname not in ("localhost", "127.0.0.1", "::1")
            or request.headers.get("origin") != str(request.base_url).rstrip("/")
            or request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
        raise ValueError("请从助手本机页面操作")


def turn_hash(turn: dict) -> str:
    serialized = json.dumps(turn, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def annotate(data: dict) -> None:
    data["drafts"] = []
    try:
        data["changes"] = changes.history(data["id"])
        links = inbox.linked_proposals(data["id"])
        saved = {(r["idx"], r["fingerprint"]): r for r in links}
        for index, turn in enumerate(data["review_turns"]):
            signature = turn_hash(turn)
            turn["fingerprint"] = signature
            # Compute display metadata after hashing. Never rewrite historical evidence.
            if turn.get("answer_by") == "ai" and turn.get("sources"):
                turn["unchecked"] = unsupported_numbers(turn.get("answer") or "", dialog.evidence_texts(turn))
                turn["cautions"] = answer_cautions(turn.get("answer") or "", turn["sources"])
            turn["sources"] = annotate_refs(turn.get("sources", []), turn.get("question", ""))
            item = draft_for(turn)
            if not item:
                continue
            item.update(index=index, fingerprint=signature, state="")
            if previous := saved.get((index, signature)):
                for name in ("state", "target", "suggestion", "proposal_id"):
                    item[name] = previous[name]
            data["drafts"].append(item)
        for entry in data.get("discussions", []):
            idx = entry.get("index")
            if type(idx) is int and 0 <= idx < len(data["review_turns"]):
                entry["unchecked"] = dialog.discussion_flags(data["review_turns"][idx], entry.get("history", []))
    except Exception:
        log.exception("Could not prepare review suggestions")
        data["draft_warning"] = "建议提取未完成，仍可手动提交。"


def turn_at(engine, sid: str, index: int) -> dict:
    if index < 0:
        raise ValueError("题目编号无效")
    try:
        return engine.session_detail(sid)["review_turns"][index]
    except (IndexError, KeyError) as exc:
        raise ValueError("原问答不可用，请刷新记录") from exc


def failure(exc: Exception) -> JSONResponse:
    if isinstance(exc, ValueError):
        message = str(exc)
    else:
        log.exception("Review operation failed")
        message = "操作失败，请核对本地资料后重试"
    return JSONResponse({"ok": False, "message": message}, status_code=400)


def review_routes(engine) -> APIRouter:
    router = APIRouter()

    @router.post("/api/sessions/{sid}/trace")
    def trace_question(request: Request, sid: str, index: int = Body(..., ge=0),
                       project: str = Body(...), fingerprint: str = Body(...)):
        try:
            require_local(request)
            turn = turn_at(engine, sid, index)
            if fingerprint != turn_hash(turn):
                raise ValueError("原题或证据已变化，请刷新记录")
            return JSONResponse(trace(turn, project), headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return failure(exc)

    @router.post("/api/sessions/{sid}/drafts")
    def submit(sid: str, index: int = Body(..., ge=0), target: str = Body(...),
               suggestion: str = Body(..., max_length=3000), fingerprint: str = Body(...)):
        try:
            turn = turn_at(engine, sid, index)
            item = draft_for(turn)
            if not item or fingerprint != turn_hash(turn):
                raise ValueError("原题或证据已变化，请刷新后重新核对")
            item["fingerprint"] = fingerprint
            return {"ok": True, **inbox.save_review(sid, index, turn, item, target, suggestion)}
        except Exception as exc:
            return failure(exc)

    return router
