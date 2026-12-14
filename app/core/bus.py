"""线程安全事件总线：采集/ASR/LLM 线程 -> WebSocket 前端。"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any

log = logging.getLogger(__name__)


class EventBus:
    def __init__(self, recent_size: int = 200) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: set[asyncio.Queue] = set()
        self._recent: deque[dict] = deque(maxlen=recent_size)
        self._lock = threading.RLock()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        event = dict(event)
        event.setdefault("ts", round(time.time(), 3))
        with self._lock:
            self._recent.append(event)
            subs = list(self._subs)
            loop = self._loop
        if not subs or loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._fanout(event, subs), loop)
        except Exception:  # 事件循环已退出，忽略
            pass

    async def _fanout(self, event: dict, subs: list[asyncio.Queue]) -> None:
        for q in subs:
            if q.full():
                try:
                    q.get_nowait()
                except Exception:
                    pass
            try:
                q.put_nowait(event)
            except Exception:
                pass

    def recent(self, kind: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            items = list(self._recent)
        if kind:
            items = [e for e in items if e.get("type") == kind]
        return items[-limit:]
