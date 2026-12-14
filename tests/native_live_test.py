"""真实悬浮窗联调：配置本地假模型 -> 开始采集 -> 播放中文问题 -> 等待转写与作答 -> 停止。

仅用于验证，运行结束后会把配置恢复为默认 DeepSeek 地址（Key 留空）。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
import winsound
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8750"


def call(path: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    tts = ROOT / "data" / "_selfcheck" / "tts.wav"
    if not tts.exists():
        print("缺少 tts.wav")
        return

    call("/api/config", {"api": {"base_url": "http://127.0.0.1:8801/v1", "api_key": "sk-fake-local", "model": "fake-flash"}})
    start = call("/api/capture/start", {})
    print("capture start:", start.get("ok"), start.get("message", ""))
    time.sleep(3)

    winsound.PlaySound(str(tts), winsound.SND_FILENAME | winsound.SND_ASYNC)
    time.sleep(13)
    state = call("/api/state")
    print("status:", state["status"])
    print("transcripts:", [(t["channel"], t["text"]) for t in state["recent"]["transcripts"]])
    print("answers:", [(a["question"], a["answer"][:50]) for a in state["recent"]["answers"]])

    stop = call("/api/capture/stop", {})
    print("capture stop:", stop.get("ok"))
    call("/api/config", {"api": {"base_url": "https://api.deepseek.com/v1", "api_key": "", "model": "deepseek-chat"}})
    print("config restored")


if __name__ == "__main__":
    main()
