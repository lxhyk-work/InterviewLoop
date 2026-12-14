"""轻量能量 VAD：自适应噪声底，按静音切分整句。"""
from __future__ import annotations

from collections import deque

import numpy as np


def frame_db(frame: np.ndarray) -> float:
    if frame.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
    return 20.0 * np.log10(max(rms, 1e-9))


class EnergyVAD:
    """把连续帧切成整句。

    push(frame) 返回 None 或一段完整的 float32 语音（含少量预卷）。
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        block_ms: int = 30,
        silence_ms: int = 650,
        min_speech_ms: int = 300,
        max_utterance_s: float = 30.0,
        margin_db: float = 8.0,
        floor_db: float = -52.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.block_ms = block_ms
        self.min_speech_ms = min_speech_ms
        self.block = max(1, int(sample_rate * block_ms / 1000))
        self.silence_frames = max(2, int(silence_ms / block_ms))
        self.min_speech_frames = max(1, int(min_speech_ms / block_ms))
        self.max_frames = max(10, int(max_utterance_s * 1000 / block_ms))
        self.margin_db = margin_db
        self.floor_db = floor_db
        self.noise_db = -65.0
        self._pre = deque(maxlen=max(1, int(250 / block_ms)))
        self._buf: list[np.ndarray] = []
        self._speech_frames = 0
        self._silence_run = 0
        self._voiced_run = 0
        self._active = False

    @property
    def threshold(self) -> float:
        return max(self.noise_db + self.margin_db, self.floor_db)

    def push(self, frame: np.ndarray) -> np.ndarray | None:
        if frame.size == 0:
            return None
        db = frame_db(frame)
        voiced = db > self.threshold

        if not voiced:
            # 只在非语音时更新噪声底，避免把人声学成噪声
            self.noise_db = 0.92 * self.noise_db + 0.08 * min(db, self.noise_db + 6.0)

        if not self._active:
            self._pre.append(frame)
            if voiced:
                self._voiced_run += 1
                if self._voiced_run >= 2:
                    self._active = True
                    self._buf = list(self._pre)
                    self._speech_frames = self._voiced_run
                    self._silence_run = 0
            else:
                self._voiced_run = 0
            return None

        # 语音中
        self._buf.append(frame)
        if voiced:
            self._speech_frames += 1
            self._silence_run = 0
        else:
            self._silence_run += 1

        if self._silence_run >= self.silence_frames or len(self._buf) >= self.max_frames:
            audio = np.concatenate(self._buf) if self._buf else None
            buf_frames = len(self._buf)
            self._buf = []
            self._active = False
            self._speech_frames = 0
            self._silence_run = 0
            self._voiced_run = 0
            self._pre.clear()
            if audio is None or buf_frames < self.min_speech_frames:
                return None
            if len(audio) / self.sample_rate < self.min_speech_ms / 1000.0:
                return None
            return audio.astype(np.float32, copy=False)
        return None

    def flush(self) -> np.ndarray | None:
        if not self._active or not self._buf:
            self._active = False
            self._buf = []
            return None
        audio = np.concatenate(self._buf).astype(np.float32, copy=False)
        self._buf = []
        self._active = False
        self._speech_frames = 0
        self._silence_run = 0
        self._voiced_run = 0
        self._pre.clear()
        if len(audio) / self.sample_rate < self.min_speech_ms / 1000.0:
            return None
        return audio
