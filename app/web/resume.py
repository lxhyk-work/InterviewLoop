"""Isolated preview and export. No endpoint here can overwrite either résumé."""
from __future__ import annotations

import hashlib
import secrets
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Literal

from fastapi import APIRouter, Body
from fastapi.responses import Response

from app.kb import resume_preview as latex
from app.kb.library import _RESUMES, _UNTRUSTED_PREFIX, _decode, _is_link_or_reparse, _make_chunks
from app.kb.locate import managed_path
from app.web.review import failure

Direction = Literal["embodied", "posttraining"]


def _version(library, direction: str) -> str:
    root = Path(library.resumes_root)
    folder = root / next(name for key, _, name in _RESUMES if key == direction)
    path = folder / "main.tex"
    if any(_is_link_or_reparse(p) for p in (root, folder, path)):
        raise ValueError("简历路径无效")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resume_routes(engine) -> APIRouter:
    routes = APIRouter(prefix="/api/resume")
    facts, downloads = {}, {}
    lock = Lock()

    def cache(store: dict, item: tuple) -> str:
        key = secrets.token_urlsafe(24)
        with lock:
            for k in list(store):
                if store[k][0] < monotonic() or len(store) >= 64:
                    store.pop(k)
            store[key] = (monotonic() + 900, *item)
        return key

    @routes.get("/lines")
    def lines(direction: Direction):
        try:
            items, version = latex.candidate_snapshot(engine.library, direction)
            return {"ok": True, "items": items, "version": version}
        except Exception as exc:
            return failure(exc)

    @routes.post("/facts")
    def search(query: str = Body(..., max_length=300),
               project: Literal["trainlab", "backend", "embodied"] = Body(...)):
        try:
            if not query.strip():
                raise ValueError("请输入需要核实的技术或结果")
            rows = []
            for hit in engine.library.search(query, project=project, k=5):
                if hit["project"] != project or not hit["text"].startswith(_UNTRUSTED_PREFIX):
                    continue
                path = managed_path(engine.library.root, hit)
                raw = path.read_bytes()
                excerpt = hit["text"].removeprefix(_UNTRUSTED_PREFIX)
                # A concurrent edit can make an index hit stale before we cache it.
                if not any(c["text"] == excerpt and c["section"] == hit["section"] and c["line"] == hit["line"]
                           for c in _make_chunks(_decode(raw), hit["source"])):
                    raise ValueError("检索期间知识库已变化，请重新检索")
                fact = excerpt.split("\n", 2)[-1]
                digest = hashlib.sha256(raw).hexdigest()
                rows.append({**hit, "id": cache(facts, ({**hit, "text": fact}, digest)), "text": fact})
            return {"ok": True, "items": rows}
        except Exception as exc:
            return failure(exc)

    @routes.post("/preview")
    def preview(direction: Direction = Body(...), line: int = Body(..., ge=1),
                replacement: str = Body(..., min_length=1, max_length=600),
                fact_id: str = Body(...), confirmed: bool = Body(False), version: str = Body(...)):
        try:
            entry = facts.get(fact_id)
            if not confirmed or not entry or entry[0] < monotonic():
                raise ValueError("请重新检索并确认依据")
            _, hit, digest = entry
            source = managed_path(engine.library.root, hit)
            if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                raise ValueError("知识库已变化，请重新选择依据")
            if version != _version(engine.library, direction):
                raise ValueError("简历已变化，请重新选择条目")
            result = latex.preview(engine.library, direction, line, replacement, hit["text"])
            if result["sha256"] != version:
                raise ValueError("简历版本变化，请重新载入")
            folder = next(name for key, _, name in _RESUMES if key == direction)
            check = latex.compile_copy(result["tex"], font_dir=engine.library.resumes_root / folder / "fonts")
            download = ""
            if check["ok"] and check["pages"] == 1:
                key = cache(downloads, (direction, result["tex"], version, hit, digest))
                download = "/api/resume/download/" + key
            return {"ok": True, "diff": result["diff"], "compiled": bool(download),
                    "pages": check["pages"], "message": check["message"], "download": download}
        except Exception as exc:
            return failure(exc)

    @routes.get("/download/{key}")
    def download(key: str):
        item = downloads.get(key)
        if not item or item[0] < monotonic():
            return failure(ValueError("副本已过期，请重新预览"))
        try:
            _, direction, data, version, hit, digest = item
            path = managed_path(engine.library.root, hit)
            if _version(engine.library, direction) != version or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError("资料已更新，请重新预览")
            return Response(content=data, media_type="application/octet-stream", headers={
                "Content-Disposition": f'attachment; filename="{direction}-review.tex"', "Cache-Control": "no-store"})
        except Exception as exc:
            return failure(exc)

    return routes
