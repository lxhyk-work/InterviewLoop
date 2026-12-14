from __future__ import annotations
import re
import threading
import unicodedata

from app.core.drafts import draft_for
from typing import Any, Iterable, Literal

BatchState = Literal["idle", "running", "pausing", "paused", "stopped", "done", "failed"]
FOCUSES: tuple[str, str, str] = ("事实核实", "技术深挖", "开放讨论")
_ACTIVE = frozenset({"running", "pausing", "paused"})
_NON_ALNUM = re.compile(r"[\W_]+")

def _copy_summary(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"question": x["question"], "suggestions": list(x["suggestions"]), "origins": [dict(o) for o in x["origins"]]} for x in items]
def _stop_runner(runner: Any) -> None:
    try:
        if callable(getattr(runner, "stop", None)): runner.stop()
    except Exception: pass

class DuelBatch:
    def __init__(self, engine: Any) -> None:
        self._engine, self._lock = engine, threading.Lock()
        self._stop_ev, self._resume_ev = threading.Event(), threading.Event()
        self._resume_ev.set()
        self._state: BatchState = "idle"
        self._sessions: list[str] = []
        self._summary: list[dict[str, Any]] = []
        self._position, self._error, self._runner = 0, "", None
        self._thread: threading.Thread | None = None

    @property
    def state(self) -> BatchState:
        with self._lock: return self._state
    def running(self) -> bool:
        with self._lock: return self._state in _ACTIVE
    def status(self) -> dict[str, Any]:
        with self._lock: return self._snapshot()

    def start(self, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if self._state in _ACTIVE: return self._snapshot()
            prev = self._thread
        if prev and prev.is_alive(): prev.join(timeout=5.0)
        with self._lock:
            if self._state in _ACTIVE or (self._thread and self._thread.is_alive()): return self._snapshot()
            self._stop_ev.clear()
            self._resume_ev.set()
            self._state, self._sessions, self._summary = "running", [], []
            self._position, self._error, self._runner = 0, "", None
            self._thread = threading.Thread(target=self._run, args=(dict(settings or {}),), daemon=True)
            self._thread.start()
            return self._snapshot()

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if self._state == "running":
                self._resume_ev.clear()
                self._state = "pausing"
            return self._snapshot()
    def resume(self) -> dict[str, Any]:
        with self._lock:
            if self._state in ("pausing", "paused"):
                self._state = "running"
                self._resume_ev.set()
            return self._snapshot()
    def stop(self) -> dict[str, Any]:
        runner: Any = None
        with self._lock:
            if self._state in _ACTIVE:
                self._stop_ev.set()
                self._resume_ev.set()
                self._state, runner = "stopped", self._runner
            snap = self._snapshot()
        _stop_runner(runner)
        return snap

    def checkpoint(self) -> bool:
        while True:
            with self._lock:
                if self._stop_ev.is_set() or self._state == "failed": return False
                if self._resume_ev.is_set(): return True
                if self._state == "pausing": self._state = "paused"
            self._resume_ev.wait()

    def _run(self, base: dict[str, Any]) -> None:
        merged: dict[str, dict[str, Any]] = {}
        try:
            for idx, focus in enumerate(FOCUSES):
                if not self.checkpoint(): return
                cfg = {**base, "mode": "auto", "batch_focus": focus, "auto_discuss": idx == 2}
                res = self._engine.duel_start(cfg, _batch=self)
                sid = res.get("session") if isinstance(res, dict) else None
                runner = getattr(self._engine, "duel_runner", None)
                if not isinstance(sid, str) or not sid or runner is None: raise RuntimeError("invalid duel_start result")
                with self._lock:
                    self._sessions.append(sid)
                    self._runner, stopped = runner, self._stop_ev.is_set()
                if stopped: _stop_runner(runner)
                runner.join()
                with self._lock:
                    self._runner = None if self._runner is runner else self._runner
                    stopped = self._stop_ev.is_set()
                err = "" if stopped else str(getattr(runner, "error", "") or "")
                self._merge_session(sid, merged, ignore_err=bool(stopped or err))
                if stopped or err:
                    if err: self._fail(err)
                    return
                with self._lock:
                    if self._stop_ev.is_set(): return
                    self._position = idx + 1
            with self._lock:
                if not self._stop_ev.is_set():
                    self._state = "done"
                    self._resume_ev.set()
        except Exception as exc: self._fail(str(exc) or exc.__class__.__name__)

    def _merge_session(self, sid: str, merged: dict[str, dict[str, Any]], ignore_err: bool = False) -> None:
        try:
            detail = self._engine.session_detail(sid)
            turns = (detail.get("review_turns") or []) if isinstance(detail, dict) else []
            for i, t in enumerate(turns):
                raw = t.get("question") if isinstance(t, dict) else None
                key = _NON_ALNUM.sub("", unicodedata.normalize("NFKC", raw).casefold()) if isinstance(raw, str) else ""
                if key:
                    group = merged.setdefault(key, {"question": raw.strip(), "origins": [], "suggestions": []})
                    group["origins"].append({"sid": sid, "index": i})
                    issue = draft_for(t)
                    if issue and issue["suggestion"] not in group["suggestions"]:
                        group["suggestions"].append(issue["suggestion"])
            with self._lock: self._summary = _copy_summary(merged.values())
        except Exception:
            if not ignore_err: raise

    def _fail(self, msg: str) -> None:
        with self._lock:
            self._runner = None
            if not self._stop_ev.is_set():
                self._state, self._error = "failed", msg
                self._resume_ev.set()
    def _snapshot(self) -> dict[str, Any]:
        return {"state": self._state, "sessions": list(self._sessions), "position": self._position, "summary": _copy_summary(self._summary), "error": self._error}
