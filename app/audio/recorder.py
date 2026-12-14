"""把 16k 单声道 int16 连续写入 WAV 文件。"""
from __future__ import annotations

import threading
import wave
from pathlib import Path

import numpy as np


class WavRecorder:
    def __init__(self, path: Path, sample_rate: int = 16000) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._wf = wave.open(str(path), "wb")
        self._wf.setnchannels(1)
        self._wf.setsampwidth(2)
        self._wf.setframerate(sample_rate)
        self._lock = threading.Lock()
        self._frames = 0

    def write(self, frame: np.ndarray) -> None:
        if frame.size == 0:
            return
        data = np.clip(frame, -1.0, 1.0)
        pcm = (data * 32767.0).astype(np.int16)
        with self._lock:
            self._wf.writeframes(pcm.tobytes())
            self._frames += pcm.size

    @property
    def seconds(self) -> float:
        with self._lock:
            return self._frames / max(1, self._wf.getframerate())

    def close(self) -> None:
        with self._lock:
            try:
                self._wf.close()
            except Exception:
                pass
