"""Bind paragraph changes to a stored turn, an exact preview and explicit local approval."""
from __future__ import annotations

import difflib
import secrets
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Body, Request

from app.kb import changes, inbox
from app.kb.locate import locate
from app.web.review import failure, require_local, turn_at, turn_hash


def _context(engine, sid: str, proposal_id: str, source_index: int) -> tuple[dict, str]:
    link = next((x for x in inbox.linked_proposals(sid) if x["proposal_id"] == proposal_id), None)
    if not link or link["state"] != "pending" or link["category"] == "mismatch":
        raise ValueError("建议已关闭或来源存在冲突，请先核对")
    turn = turn_at(engine, sid, link["idx"])
    if turn_hash(turn) != link["fingerprint"] or not 0 <= source_index < len(turn["sources"]):
        raise ValueError("历史证据变化或缺失，请先核对")
    ref = turn["sources"][source_index]
    if link["target"] != "kb:" + str(ref.get("project")):
        raise ValueError("请选择同一项目的证据")
    return {**ref, "session": sid, "proposal_id": proposal_id}, turn["question"]


def revision_routes(engine) -> APIRouter:
    router = APIRouter(prefix="/api/sessions/{sid}/revisions")
    pending = {}
    lock = Lock()

    @router.post("/locate")
    def original(sid: str, proposal_id: str = Body(...), source_index: int = Body(...)):
        try:
            ref, _ = _context(engine, sid, proposal_id, source_index)
            info = locate(engine.library.root, ref)
            return {"ok": True, "old": info["old"], "sha256": info["sha256"]}
        except Exception as exc:
            return failure(exc)

    @router.post("/preview")
    def preview(sid: str, proposal_id: str = Body(...), source_index: int = Body(...),
                sha256: str = Body(...), replacement: str = Body(..., max_length=5000)):
        try:
            ref, _ = _context(engine, sid, proposal_id, source_index)
            info = locate(engine.library.root, ref)
            if sha256 != info["sha256"]:
                raise ValueError("文件已变化，请重新定位")
            replacement = replacement.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
            replacement = changes.validate_replacement(replacement)
            if not replacement.strip() or replacement == info["old"].replace("\r\n", "\n"):
                raise ValueError("请填写有改动的段落")
            diff = difflib.unified_diff(info["old"].splitlines(), replacement.splitlines(),
                                        fromfile="原文", tofile="拟改", lineterm="", n=5000)
            token = secrets.token_urlsafe(32)
            with lock:
                now = monotonic()
                for key in list(pending):
                    if pending[key][0] < now or pending[key][1:3] == (sid, proposal_id):
                        pending.pop(key)
                pending[token] = (now + 600, sid, proposal_id, source_index, sha256, replacement)
            return {"ok": True, "diff": "\n".join(diff), "token": token}
        except Exception as exc:
            return failure(exc)

    @router.post("/apply")
    def apply(sid: str, request: Request, token: str = Body(..., embed=True)):
        try:
            require_local(request)
            with lock:
                approval = pending.pop(token, None)
            if not approval or approval[0] < monotonic() or approval[1] != sid:
                raise ValueError("预览已失效，请重新核对")
            _, _, proposal_id, source_index, digest, new = approval
            ref, question = _context(engine, sid, proposal_id, source_index)
            result = changes.write_change(engine.library, ref, digest, new, question)
            return {"ok": True, **result}
        except Exception as exc:
            return failure(exc)

    @router.post("/undo")
    def undo(sid: str, request: Request, change_id: str = Body(..., embed=True)):
        try:
            require_local(request)
            if not any(x["change_id"] == change_id and not x["undone"] for x in changes.history(sid)):
                raise ValueError("找不到可恢复的修改")
            return {"ok": True, **changes.undo_change(engine.library, change_id)}
        except Exception as exc:
            return failure(exc)

    return router
