"""命令行自检：环境、设备、模型、资料库。不打开界面，排查问题用。

用法：
  python -m app.selfcheck
  python -m app.selfcheck --record 5          # 录 5 秒系统声音到 data/_selfcheck
  python -m app.selfcheck --asr <wav 文件>
  python -m app.selfcheck --llm               # 测试模型接口（需已配置 key）
"""
from __future__ import annotations

import argparse
import sys
import time
import wave
from pathlib import Path

import numpy as np

from app.config import DATA_DIR, load_config
from app.kb.store import KBStore
from app.llm.client import LLMClient


def _ok(message: str) -> None:
    print(f"  [OK] {message}")


def _warn(message: str) -> None:
    print(f"  [!!] {message}")


def _fail(message: str) -> None:
    print(f"  [XX] {message}")


def check_env() -> None:
    print("\n== 环境 ==")
    print(f"  Python {sys.version.split()[0]}  ({sys.executable})")
    if sys.version_info < (3, 10):
        _fail("需要 Python 3.10+")
    else:
        _ok("Python 版本可用")

    for name in ("soundcard", "numpy", "faster_whisper", "openai", "fastapi", "webview"):
        try:
            __import__(name)
            _ok(f"依赖 {name}")
        except Exception as exc:
            _fail(f"依赖 {name} 不可用：{exc}")


def check_devices() -> None:
    print("\n== 音频设备 ==")
    from app.audio.capture import list_devices

    data = list_devices()
    if data.get("error"):
        _fail(data["error"])
        return
    loops = data.get("loopback") or []
    mics = data.get("mic") or []
    print(f"  默认输出: {data.get('default_loopback') or '无'}")
    print(f"  默认麦克风: {data.get('default_mic') or '无'}")
    print(f"  回环设备 {len(loops)} 个：")
    for d in loops:
        print(f"    - {d['name']}")
    print(f"  麦克风 {len(mics)} 个：")
    for d in mics:
        print(f"    - {d['name']}")
    if loops:
        _ok("回环设备可用")
    else:
        _warn("没有回环设备。部分蓝牙耳机不支持，建议换有线耳机或扬声器再试")


def check_kb(cfg: dict) -> KBStore:
    print("\n== 资料库 ==")
    kb = KBStore(DATA_DIR / "kb")
    kb.load()
    items = kb.list()
    if not items:
        _warn("还没有上传资料。到界面「资料」页上传简历/项目文档")
    else:
        for item in items:
            tag = " [简历]" if item["is_resume"] else ""
            print(f"  - {item['name']}  {item['chars']} 字{tag}")
        _ok(f"共 {len(items)} 份资料，简历：{kb.resume_name() or '未指定'}")
        refs = kb.search("项目难点和优化", k=2)
        if refs:
            _ok(f"检索可用，命中 {len(refs)} 条片段")
    return kb


def check_llm(cfg: dict) -> None:
    print("\n== 模型接口 ==")
    api = cfg.get("api", {})
    print(f"  base_url: {api.get('base_url')}")
    print(f"  model: {api.get('model')}")
    if not api.get("api_key"):
        _warn("还没有填写 API Key")
        return
    try:
        reply = LLMClient(cfg).test()
        _ok(f"连接成功：{reply[:40]}")
    except Exception as exc:
        _fail(str(exc))


def record_loopback(seconds: float) -> Path:
    print(f"\n== 录制系统声音 {seconds:.0f} 秒 ==")
    from app.audio.capture import _open_recorder, _to_mono, resolve_microphone, resample_linear
    from app.audio.recorder import WavRecorder

    mic = resolve_microphone("loopback", "")
    rec, rate, channels = _open_recorder(mic, 48000)
    out_dir = DATA_DIR / "_selfcheck"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / time.strftime("loop-%Y%m%d-%H%M%S.wav")
    recorder = WavRecorder(path, 16000)
    block = int(rate * 0.03)
    frames = 0
    try:
        print(f"  设备：{mic.name}  {rate}Hz/{channels}ch -> 16kHz mono")
        print("  请让电脑播放一段人声（比如面试问题音频）…")
        deadline = time.time() + seconds
        while time.time() < deadline:
            data = rec.record(numframes=block)
            if data is None or len(data) == 0:
                continue
            mono = _to_mono(data)
            recorder.write(resample_linear(mono, rate, 16000))
            frames += len(mono)
    finally:
        try:
            rec.__exit__(None, None, None)
        except Exception:
            pass
        recorder.close()
    _ok(f"已保存 {frames / rate:.1f} 秒音频：{path}")
    return path


def transcribe_file(path: Path) -> None:
    print(f"\n== 转写测试：{path} ==")
    from faster_whisper import WhisperModel

    cfg = load_config()["asr"]
    print(f"  模型 {cfg['model']}（首次会下载）…")
    model = WhisperModel(
        cfg["model"],
        device=cfg.get("device", "cpu"),
        compute_type=cfg.get("compute_type", "int8"),
        download_root=cfg.get("download_root"),
    )
    with wave.open(str(path), "rb") as fh:
        channels = fh.getnchannels()
        rate = fh.getframerate()
        raw = fh.readframes(fh.getnframes())
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    started = time.time()
    segments, info = model.transcribe(audio, language="zh", beam_size=1, vad_filter=False)
    text = "".join(s.text for s in segments).strip()
    print(f"  耗时 {time.time() - started:.1f}s，时长 {len(audio) / rate:.1f}s")
    if text:
        _ok("识别结果：" + text[:300])
    else:
        _warn("没有识别到文字")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=float, default=0, help="录制系统声音若干秒")
    parser.add_argument("--asr", type=str, default="", help="转写指定 wav 文件")
    parser.add_argument("--llm", action="store_true", help="测试模型接口")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    print("面试助手 · 自检")
    cfg = load_config()
    check_env()
    check_devices()
    kb = check_kb(cfg)
    if args.llm:
        check_llm(cfg)

    wav_path = None
    if args.record:
        try:
            wav_path = record_loopback(args.record)
        except Exception as exc:
            _fail(f"录制失败：{exc}")

    target = Path(args.asr) if args.asr else wav_path
    if target and target.exists():
        try:
            transcribe_file(target)
        except Exception as exc:
            _fail(f"转写失败：{exc}")
    elif args.asr:
        _fail(f"文件不存在：{args.asr}")

    print("\n自检结束。")


if __name__ == "__main__":
    main()
