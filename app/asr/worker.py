"""faster-whisper 转写：单模型实例 + 优先级队列（面试官通道优先）。"""
from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

_HALLUCINATIONS = (
    "请不吝点赞",
    "订阅",
    "字幕由",
    "字幕組",
    "谢谢观看",
    "谢谢大家观看",
    "明镜与点点",
    "amara.org",
    "www.",
)


def _clean(text: str) -> str:
    text = " ".join(text.split())
    text = text.replace(" ，", "，").replace(" 。", "。").replace(" ?", "？")
    for bad in _HALLUCINATIONS:
        if bad.lower() in text.lower():
            return ""
    # 只有标点/空白
    if not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text):
        return ""
    return text


class ASRWorker:
    def __init__(
        self,
        cfg: dict,
        kb,
        on_transcript: Callable[[str, str], None],
        on_status: Callable[[str, str], None],
    ) -> None:
        self.cfg = cfg
        self.kb = kb
        self.on_transcript = on_transcript
        self.on_status = on_status
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._model = None
        self._model_error = ""
        self._prompt = ""
        self._prompt_at = 0.0
        self._err_shown = False
        self._lock = threading.Lock()

    # ---------- 生命周期 ----------
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="asr-worker", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
        try:
            self._queue.put_nowait((999999, next(self._seq), "__stop__", None))
        except Exception:
            pass
        if thread:
            thread.join(timeout=3)
            if thread.is_alive():
                # 模型还在下载/加载时无法立刻退出；保留引用，避免重复起线程
                log.warning("ASR 线程仍在退出中，稍后自动恢复")
                return
        with self._lock:
            if self._thread is thread:
                self._thread = None

    def reload(self, cfg: dict) -> None:
        self.cfg = cfg
        self.stop()
        self._model = None
        self._model_error = ""
        self._queue = queue.PriorityQueue()
        self.start()

    # ---------- 提交 ----------
    def submit(self, channel: str, audio: np.ndarray, priority: int = 1) -> None:
        if audio is None or len(audio) == 0:
            return
        self.start()
        if self._queue.qsize() > 24:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
        self._queue.put((priority, next(self._seq), channel, audio))

    # ---------- 主循环 ----------
    def _run(self) -> None:
        self.on_status("loading", f"正在加载 Whisper 模型（{self.cfg.get('model', 'small')}）…")
        try:
            model = self._load_model()
            self._model = model
            self.on_status("ready", f"Whisper {self.cfg.get('model', 'small')} 就绪")
        except Exception as exc:
            self._model_error = str(exc)
            log.exception("ASR 模型加载失败")
            self.on_status("error", f"语音模型加载失败：{exc}")
            self._model = None

        while True:
            try:
                priority, _, channel, audio = self._queue.get(timeout=0.5)
            except queue.Empty:
                if self._stop.is_set():
                    break
                continue
            if channel == "__stop__":
                break
            if self._model is None:
                # 模型不可用时只提示一次，避免刷屏
                if self._model_error and not getattr(self, "_err_shown", False):
                    self._err_shown = True
                    self.on_status("error", f"无法转写：{self._model_error}")
                continue
            try:
                text = self._transcribe(audio)
            except Exception as exc:
                log.warning("转写失败: %s", exc)
                continue
            text = _clean(text)
            if text:
                self.on_transcript(channel, text)

    def _load_model(self):
        from faster_whisper import WhisperModel

        cfg = self.cfg
        root = cfg.get("download_root") or None
        if root:
            from pathlib import Path

            Path(root).mkdir(parents=True, exist_ok=True)
        model = WhisperModel(
            cfg.get("model", "small"),
            device=cfg.get("device", "cpu"),
            compute_type=cfg.get("compute_type", "int8"),
            download_root=root,
        )
        return model

    def _initial_prompt(self) -> str:
        now = time.time()
        if self._prompt and now - self._prompt_at < 300:
            return self._prompt
        try:
            kws = self.kb.keywords(limit=24) if self.kb else []
        except Exception:
            kws = []
        base = "以下是中文面试对话，可能夹杂英文技术名词。"
        if kws:
            base += "常见词汇：" + "、".join(kws)
        self._prompt = base[:240]
        self._prompt_at = now
        return self._prompt

    def _transcribe(self, audio: np.ndarray) -> str:
        language = self.cfg.get("language", "zh")
        lang = None if not language or language == "auto" else language
        segments, _info = self._model.transcribe(
            audio,
            language=lang,
            beam_size=int(self.cfg.get("beam_size", 1) or 1),
            best_of=1,
            temperature=0.0,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt=self._initial_prompt() or None,
        )
        return "".join(seg.text for seg in segments).strip()
