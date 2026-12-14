"""真实音频链路测试：播放一段中文语音 -> 回环录制 -> VAD 切句 -> Whisper 转写。

前置：先运行
  powershell -NoProfile -Command "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.SelectVoice('Microsoft Huihui Desktop'); $s.SetOutputToWaveFile('data\\_selfcheck\\tts.wav'); $s.Speak('请介绍一下你简历里这个推荐系统项目，你主要负责哪一部分？'); $s.Dispose()"

然后： .venv\\Scripts\\python.exe tests\\audio_e2e.py
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.audio.capture import _open_recorder, _to_mono, resolve_microphone, resample_linear  # noqa: E402
from app.audio.recorder import WavRecorder  # noqa: E402
from app.audio.vad import EnergyVAD  # noqa: E402


def main() -> None:
    tts = ROOT / "data" / "_selfcheck" / "tts.wav"
    if not tts.exists():
        print(f"缺少测试语音：{tts}\n请先按文件顶部注释生成 tts.wav")
        return

    try:
        import winsound
    except Exception:
        print("需要 Windows winsound")
        return

    mic = resolve_microphone("loopback", "")
    rec, rate, channels = _open_recorder(mic, 47500)
    out_path = ROOT / "data" / "_selfcheck" / "loopback-e2e.wav"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    recorder = WavRecorder(out_path, 16000)
    vad = EnergyVAD(16000, block_ms=30, silence_ms=650, min_speech_ms=250, max_utterance_s=20)
    utterances: list[np.ndarray] = []
    peak_db = -120.0
    block = max(256, int(rate * 0.03))

    try:
        print(f"设备：{mic.name}  {rate}Hz/{channels}ch")
        print("播放测试语音并录制 10 秒…")
        winsound.PlaySound(str(tts), winsound.SND_FILENAME | winsound.SND_ASYNC)
        deadline = time.time() + 10
        while time.time() < deadline:
            data = rec.record(numframes=block)
            if data is None or len(data) == 0:
                continue
            mono = _to_mono(data)
            pcm = resample_linear(mono, rate, 16000)
            recorder.write(pcm)
            rms = float(np.sqrt(np.mean(np.square(mono, dtype=np.float64))))
            peak_db = max(peak_db, 20 * np.log10(max(rms, 1e-9)))
            utt = vad.push(pcm)
            if utt is not None:
                utterances.append(utt)
    finally:
        try:
            rec.__exit__(None, None, None)
        except Exception:
            pass
        recorder.close()
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass

    last = vad.flush()
    if last is not None:
        utterances.append(last)

    print(f"录制电平峰值：{peak_db:.1f} dBFS，WAV：{out_path}")
    if not utterances:
        print("[XX] VAD 没有切出语音。检查系统音量、默认输出设备是否与回环设备一致。")
        return
    audio = np.concatenate(utterances)
    print(f"[OK] VAD 切出 {len(utterances)} 段，合计 {len(audio) / 16000:.2f}s")

    from faster_whisper import WhisperModel

    print("加载 Whisper small 转写…")
    started = time.time()
    model = WhisperModel("small", device="cpu", compute_type="int8", download_root=str(ROOT / "data" / "models"))
    segments, _ = model.transcribe(audio, language="zh", beam_size=1, vad_filter=False)
    text = "".join(s.text for s in segments).strip()
    print(f"耗时 {time.time() - started:.1f}s，结果：{text}")
    if "推荐" in text or "项目" in text:
        print("[OK] 端到端音频链路可用")
    else:
        print("[!!] 识别结果与测试语音差异较大，检查音量/设备")


if __name__ == "__main__":
    main()
