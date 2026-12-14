"""WASAPI 双通道采集：系统回环（面试官）与麦克风（我），互不混合。"""
from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

import numpy as np

try:
    import soundcard as sc
except Exception:  # pragma: no cover - 环境缺依赖时给出可读提示
    sc = None

log = logging.getLogger(__name__)


def soundcard_available() -> bool:
    return sc is not None


def list_devices() -> dict:
    if sc is None:
        return {"loopback": [], "mic": [], "error": "soundcard 未安装，请运行 start.bat"}
    try:
        mics = sc.all_microphones(include_loopback=False)
        all_mics = sc.all_microphones(include_loopback=True)
    except Exception as exc:  # 某些系统上 WASAPI 初始化失败
        log.warning("枚举音频设备失败: %s", exc)
        return {"loopback": [], "mic": [], "error": f"枚举设备失败：{exc}"}

    mic_ids = {m.id for m in mics}
    loopback = []
    for m in all_mics:
        try:
            is_loop = bool(getattr(m, "isloopback", False)) or m.id not in mic_ids
        except Exception:
            is_loop = m.id not in mic_ids
        if is_loop:
            loopback.append({"id": m.id, "name": m.name})

    return {
        "loopback": loopback,
        "mic": [{"id": m.id, "name": m.name} for m in mics],
        "default_loopback": _default_loopback_name(),
        "default_mic": _default_mic_name(),
        "error": "",
    }


def _default_speaker():
    try:
        return sc.default_speaker() if sc else None
    except Exception:
        return None


def _default_loopback_name() -> str:
    sp = _default_speaker()
    return getattr(sp, "name", "") if sp else ""


def _default_mic_name() -> str:
    try:
        mic = sc.default_microphone() if sc else None
        return getattr(mic, "name", "") if mic else ""
    except Exception:
        return ""


def resolve_microphone(kind: str, device_id: str = ""):
    """kind = loopback | mic。device_id 为空时用系统默认。"""
    if sc is None:
        raise RuntimeError("soundcard 未安装")
    if device_id:
        mic = sc.get_microphone(id=device_id, include_loopback=True)
        if mic is None:
            raise RuntimeError(f"找不到音频设备：{device_id}")
        return mic

    if kind == "loopback":
        sp = _default_speaker()
        if sp is None:
            raise RuntimeError("系统没有默认扬声器，无法采集面试官声音")
        mic = sc.get_microphone(id=str(sp.name), include_loopback=True)
        if mic is None:
            raise RuntimeError("默认扬声器不支持回环采集，请在设置里换一个输出设备")
        return mic

    mic = sc.default_microphone()
    if mic is None:
        raise RuntimeError("系统没有默认麦克风")
    return mic


def _open_recorder(mic, preferred_rate: int):
    combos: list[tuple[int, int]] = []
    for rate, ch in (
        (preferred_rate, 2),
        (preferred_rate, 1),
        (48000, 2),
        (48000, 1),
        (44100, 2),
        (44100, 1),
        (16000, 1),
    ):
        if (rate, ch) not in combos:
            combos.append((rate, ch))

    last_err: Exception | None = None
    for rate, channels in combos:
        rec = None
        try:
            rec = mic.recorder(samplerate=rate, channels=channels, blocksize=max(128, int(rate * 0.03)))
            rec.__enter__()
            return rec, rate, channels
        except Exception as exc:
            last_err = exc
            if rec is not None:
                try:
                    rec.__exit__(None, None, None)
                except Exception:
                    pass
    raise RuntimeError(f"无法打开录音设备（尝试了多种采样率）：{last_err}")


def _to_mono(data: np.ndarray) -> np.ndarray:
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 2:
        if arr.shape[1] == 1:
            return arr[:, 0]
        return arr.mean(axis=1).astype(np.float32, copy=False)
    return arr


def resample_linear(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or x.size == 0:
        return x.astype(np.float32, copy=False)
    n_out = max(1, int(round(x.size * dst_rate / src_rate)))
    src_idx = np.linspace(0.0, x.size - 1.0, n_out, dtype=np.float64)
    out = np.interp(src_idx, np.arange(x.size, dtype=np.float64), x)
    return out.astype(np.float32, copy=False)


class CaptureChannel(threading.Thread):
    """一个采集通道：录音 -> 重采样 16k 单声道 -> 队列。"""

    def __init__(
        self,
        name: str,
        mic,
        out_queue: queue.Queue,
        sample_rate: int = 16000,
        preferred_rate: int = 48000,
        block_ms: int = 30,
        on_level: Callable[[str, float], None] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(name=f"capture-{name}", daemon=True)
        self.channel = name
        self.mic = mic
        self.queue = out_queue
        self.sample_rate = sample_rate
        self.preferred_rate = preferred_rate
        self.block_ms = block_ms
        self.on_level = on_level
        self.on_status = on_status
        self._stop_evt = threading.Event()
        self._rec = None
        self._opened = False
        self._native_rate = preferred_rate
        self._channels = 1
        self._level_at = 0.0

    def stop(self) -> None:
        self._stop_evt.set()

    def open(self) -> None:
        """同步打开设备，便于启动时立刻发现错误。"""
        self._rec, self._native_rate, self._channels = _open_recorder(self.mic, self.preferred_rate)
        self._opened = True

    def run(self) -> None:  # noqa: C901
        import time

        if not self._opened:
            try:
                self.open()
            except Exception as exc:
                log.warning("[%s] 打开失败: %s", self.channel, exc)
                if self.on_status:
                    self.on_status(self.channel, f"打开失败：{exc}")
                return

        if self.on_status:
            self.on_status(
                self.channel,
                f"采集中（{self._native_rate}Hz/{self._channels}ch -> {self.sample_rate}Hz）",
            )

        block_native = max(256, int(self._native_rate * self.block_ms / 1000))
        try:
            while not self._stop_evt.is_set():
                try:
                    data = self._rec.record(numframes=block_native)
                except Exception as exc:
                    log.warning("[%s] 读取失败: %s", self.channel, exc)
                    if self.on_status:
                        self.on_status(self.channel, f"读取失败：{exc}")
                    break
                if data is None or len(data) == 0:
                    continue
                mono = _to_mono(data)
                pcm16 = resample_linear(mono, self._native_rate, self.sample_rate)
                if pcm16.size == 0:
                    continue
                try:
                    self.queue.put_nowait(pcm16)
                except queue.Full:
                    try:
                        self.queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self.queue.put_nowait(pcm16)
                    except queue.Full:
                        pass

                if self.on_level:
                    now = time.monotonic()
                    if now - self._level_at >= 0.08:
                        self._level_at = now
                        db = 20.0 * float(np.log10(max(float(np.sqrt(np.mean(np.square(mono, dtype=np.float64)))), 1e-9)))
                        self.on_level(self.channel, db)
        finally:
            try:
                if self._rec is not None:
                    self._rec.__exit__(None, None, None)
            except Exception:
                pass
            if self.on_status:
                self.on_status(self.channel, "已停止")
