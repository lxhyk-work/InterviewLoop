"""本地 FastAPI 服务：REST + WebSocket + 静态悬浮窗页面。"""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.config import DATA_DIR, EXPORTS_DIR, public_config
from app.core.session import export_all_sessions, session_markdown
from app.kb.inbox import Target, career_propose
from app.web.review import annotate, review_routes
from app.web.revisions import revision_routes
from app.web.study import study_routes
from app.web.explore import exploration_routes
from app.web.resume import resume_routes

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

_device_cache: dict = {"at": 0.0, "data": None}


def _devices(force: bool = False) -> dict:
    now = time.time()
    if not force and _device_cache["data"] is not None and now - _device_cache["at"] < 15:
        return _device_cache["data"]
    # engine.devices 内部已捕获异常
    from app.audio.capture import list_devices

    data = list_devices()
    _device_cache.update({"at": now, "data": data})
    return data


def create_app(engine, bus, kb) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        bus.bind_loop(asyncio.get_running_loop())
        yield

    app = FastAPI(title="面试助手", lifespan=lifespan)
    app.include_router(review_routes(engine))
    app.include_router(revision_routes(engine))
    app.include_router(study_routes(engine))
    app.include_router(exploration_routes(engine))
    app.include_router(resume_routes(engine))

    def local_browser_request(url, headers) -> bool:
        # Block cross-site browser access to the loopback API, including WebSockets.
        origin = headers.get("origin")
        return (url.hostname in ("127.0.0.1", "::1", "localhost", "testserver")
                and headers.get("sec-fetch-site") != "cross-site"
                and (not origin or origin == "http://" + url.netloc))

    @app.middleware("http")
    async def no_cache_static(request, call_next):
        if not local_browser_request(request.url, request.headers):
            return JSONResponse({"ok": False, "message": "仅允许本机同源访问"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index():
        path = STATIC_DIR / "index.html"
        if not path.exists():
            return PlainTextResponse("前端文件缺失", status_code=500)
        return FileResponse(str(path), media_type="text/html; charset=utf-8")

    @app.get("/api/state")
    async def state():
        snap = engine.state_snapshot()
        return {
            "config": public_config(engine.cfg),
            "devices": _devices(),
            "kb": kb.list(),
            "library": engine.library_status(),
            "sessions": engine.sessions()[:20],
            "status": snap["status"],
            "recent": snap["recent"],
            "duel": snap["duel"],
            "paths": {"data": str(DATA_DIR), "sessions": str(engine.sessions_root)},
        }

    # ---------------- 配置 ----------------
    @app.post("/api/config")
    async def save_config_api(payload: dict = Body(default={})):
        try:
            engine.update_config(payload)
        except Exception as exc:
            return JSONResponse({"ok": False, "message": f"保存失败：{exc}"}, status_code=400)
        return {
            "ok": True,
            "message": "设置已保存",
            "config": public_config(engine.cfg),
            "status": engine.status(),
        }

    @app.get("/api/library")
    async def library_status():
        return {"ok": True, **engine.library_status()}

    @app.post("/api/library/search")
    async def library_search(payload: dict = Body(default={} )):
        query = str(payload.get("query", "") or "").strip()
        if not query:
            return JSONResponse({"ok": False, "message": "请输入检索问题"}, status_code=400)
        try:
            result = await run_in_threadpool(
                engine.library_preview,
                query,
                str(payload.get("project", "") or ""),
                max(1, min(8, int(payload.get("k", 4) or 4))),
            )
            return {"ok": True, **result}
        except Exception as exc:
            return JSONResponse({"ok": False, "message": f"检索失败：{exc}"}, status_code=400)

    @app.post("/api/config/test")
    async def test_config_api(payload: dict = Body(default={})):
        test_cfg = copy.deepcopy(engine.cfg)
        api = test_cfg.setdefault("api", {})
        for key in ("base_url", "model"):
            value = str(payload.get(key, "") or "").strip()
            if value:
                api[key] = value
        key_value = str(payload.get("api_key", "") or "").strip()
        if key_value and not key_value.startswith("****"):
            api["api_key"] = key_value
        try:
            reply = await run_in_threadpool(engine.test_llm, test_cfg)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"连接成功，模型回复：{reply[:40]}", "model": api.get("model")}

    # ---------------- 设备与采集 ----------------
    @app.get("/api/devices")
    async def devices(refresh: int = 0):
        return _devices(force=bool(refresh))

    @app.post("/api/capture/start")
    async def capture_start():
        try:
            status = await run_in_threadpool(engine.start_capture)
        except Exception as exc:
            return {"ok": False, "message": str(exc), "status": engine.status()}
        return {"ok": True, "message": "已开始", "status": status}

    @app.post("/api/capture/stop")
    async def capture_stop():
        try:
            status = await run_in_threadpool(engine.stop_capture)
        except Exception as exc:
            return {"ok": False, "message": str(exc), "status": engine.status()}
        return {"ok": True, "message": "已停止", "status": status}

    @app.post("/api/pause")
    async def pause(payload: dict = Body(default={})):
        status = engine.set_paused(bool(payload.get("paused", False)))
        return {"ok": True, "status": status}

    @app.post("/api/answer")
    async def answer(payload: dict = Body(default={})):
        result = await run_in_threadpool(engine.ask_manual, str(payload.get("question", "") or ""))
        return result

    # ---------------- 资料库 ----------------
    @app.get("/api/kb")
    async def kb_list():
        return {"items": kb.list()}

    @app.post("/api/kb/upload")
    async def kb_upload(file: UploadFile = File(...), side: str = Form("")):
        try:
            data = await file.read()
            entry = await run_in_threadpool(kb.add, file.filename or "未命名", data, side)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"已导入 {entry['name']}（{entry['chars']} 字）", "item": entry, "items": kb.list()}

    @app.get("/api/kb/{entry_id}/preview")
    async def kb_preview(entry_id: str):
        try:
            text = kb.preview(entry_id)
        except KeyError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
        return {"ok": True, "text": text}

    @app.post("/api/kb/{entry_id}/resume")
    async def kb_set_resume(entry_id: str):
        try:
            kb.set_resume(entry_id)
        except KeyError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
        return {"ok": True, "message": "已设为简历", "items": kb.list()}

    @app.delete("/api/kb")
    async def kb_clear():
        try:
            count = await run_in_threadpool(kb.clear)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"已清空 {count} 份资料", "items": []}

    @app.delete("/api/kb/{entry_id}")
    async def kb_delete(entry_id: str):
        try:
            kb.delete(entry_id)
        except KeyError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
        return {"ok": True, "message": "已删除", "items": kb.list()}

    # ---------------- 模拟面试 ----------------
    @app.post("/api/mock/prepare")
    async def mock_prepare(payload: dict = Body(default={})):
        try:
            result = await run_in_threadpool(
                engine.mock_prepare,
                str(payload.get("jd", "") or ""),
                int(payload.get("count", 0) or 0),
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    @app.post("/api/mock/evaluate")
    async def mock_evaluate(payload: dict = Body(default={})):
        try:
            data = await run_in_threadpool(
                engine.mock_evaluate,
                str(payload.get("question", "") or ""),
                str(payload.get("answer", "") or ""),
                str(payload.get("category", "") or ""),
                int(payload.get("depth", 0) or 0),
                payload.get("thread", []) or [],
                payload.get("assisted") is True,
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "evaluation": data}

    @app.post("/api/mock/followup")
    async def mock_followup(payload: dict = Body(default={})):
        try:
            result = await run_in_threadpool(
                engine.mock_followup,
                payload.get("chain", []) or [],
                str(payload.get("category", "") or ""),
                str(payload.get("jd", "") or ""),
                int(payload.get("max_rounds", 3) or 3),
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    # ---------------- 双人模拟 ----------------
    @app.get("/api/duel/status")
    async def duel_status():
        return {"ok": True, "status": engine.duel_status()}

    @app.get("/api/batch")
    def batch_status():
        return {"ok": True, **engine.batch.status()}

    @app.post("/api/batch/{action}")
    def control_batch(action: str, payload: dict = Body(default={})):
        batch = engine.batch
        if action == "start":
            if engine.duel_status()["running"] or batch.running():
                return {"ok": False, "message": "请先结束当前对练"}
            return {"ok": True, **batch.start(payload)}
        if action in ("pause", "resume", "stop"):
            return {"ok": True, **getattr(batch, action)()}
        return {"ok": False, "message": "未知操作"}

    @app.get("/api/duel/scenarios")
    async def duel_scenarios():
        from app.cli.materials import expand_paths
        from app.cli.scenario import load_scenarios

        items = []
        for item in load_scenarios():
            i_files, _ = expand_paths(item.interviewer_paths)
            c_files, _ = expand_paths(item.candidate_paths)
            items.append(
                {
                    "name": item.name,
                    "description": item.description,
                    "persona": item.persona,
                    "rounds": item.rounds,
                    "role": item.role,
                    "interviewer_files": len(i_files),
                    "candidate_files": len(c_files),
                }
            )
        return {"items": items}

    @app.post("/api/duel/start")
    async def duel_start(payload: dict = Body(default={})):
        try:
            result = await run_in_threadpool(engine.duel_start, payload)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    @app.post("/api/duel/turn")
    async def duel_turn(payload: dict = Body(default={})):
        try:
            status = await run_in_threadpool(
                engine.duel_submit, str(payload.get("text", "") or ""), str(payload.get("action", "answer"))
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "status": status}

    @app.post("/api/duel/stop")
    async def duel_stop():
        try:
            status = await run_in_threadpool(engine.duel_stop)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "status": status}

    @app.post("/api/duel/coach")
    async def duel_coach():
        try:
            result = await run_in_threadpool(engine.duel_coach)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    @app.post("/api/mock/report")
    async def mock_report(payload: dict = Body(default={})):
        try:
            result = await run_in_threadpool(
                engine.mock_report,
                payload.get("items", []) or [],
                str(payload.get("jd", "") or ""),
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    # ---------------- 记录 ----------------
    @app.post("/api/sessions/{sid}/suggestion")
    def submit_suggestion(sid: str, target: Target = Body(...), suggestion: str = Body(..., min_length=1, max_length=3000)):
        """Only the explicitly selected text is relayed, never the session log."""
        try:
            engine.session_detail(sid)
            proposal = career_propose(target, f"面试助手 · 会话 {sid} · 待核实", suggestion.strip())
        except (KeyError, ValueError) as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)
        return {"ok": True, **proposal}

    @app.get("/api/sessions")
    async def sessions():
        return {"items": engine.sessions()}

    @app.get("/api/sessions/{sid}")
    async def session_detail(sid: str):
        try:
            data = await run_in_threadpool(engine.session_detail, sid)
            await run_in_threadpool(annotate, data)
        except KeyError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
        return {"ok": True, **data}

    @app.get("/api/sessions/{sid}/export")
    async def session_export(sid: str):
        try:
            markdown = await run_in_threadpool(session_markdown, engine.sessions_root, sid)
        except KeyError as exc:
            return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
        headers = {"Content-Disposition": f'attachment; filename="{sid}.md"'}
        return PlainTextResponse(markdown, media_type="text/markdown; charset=utf-8", headers=headers)

    @app.post("/api/sessions/export-all")
    async def sessions_export_all():
        try:
            result = await run_in_threadpool(export_all_sessions, engine.sessions_root, EXPORTS_DIR)
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **result}

    @app.get("/api/sessions/exports/{batch}/{filename}")
    async def sessions_export_file(batch: str, filename: str):
        if not batch or any(ch not in "0123456789-" for ch in batch):
            return JSONResponse({"ok": False, "message": "非法目录"}, status_code=404)
        if not filename.endswith(".md") or "/" in filename or "\\" in filename:
            return JSONResponse({"ok": False, "message": "非法文件名"}, status_code=404)
        base = (Path(EXPORTS_DIR) / batch).resolve()
        path = (base / filename).resolve()
        if path.parent != base or not path.is_file():
            return JSONResponse({"ok": False, "message": "文件不存在"}, status_code=404)
        return FileResponse(
            str(path), media_type="text/markdown; charset=utf-8", filename=filename
        )

    @app.post("/api/sessions/open-export-folder")
    async def open_export_folder(payload: dict = Body(default={})):
        batch = str(payload.get("batch", "") or "")
        if not batch or any(ch not in "0123456789-" for ch in batch):
            return JSONResponse({"ok": False, "message": "非法目录"}, status_code=400)
        base = Path(EXPORTS_DIR).resolve()
        path = (base / batch).resolve()
        if path.parent != base or not path.is_dir():
            return JSONResponse({"ok": False, "message": "目录不存在"}, status_code=404)
        try:
            os.startfile(str(path))
        except Exception as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "path": str(path)}

    # ---------------- WebSocket ----------------
    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if not local_browser_request(websocket.url, websocket.headers):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = bus.subscribe()
        try:
            await websocket.send_json({"type": "hello", "status": engine.status()})
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20)
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping", "ts": time.time()})
                    continue
                await websocket.send_json(event)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            bus.unsubscribe(queue)

    return app
