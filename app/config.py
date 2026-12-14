"""配置读写。所有可调参数集中在这里，界面设置页也改这个文件。"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
KB_DIR = DATA_DIR / "kb"
SESSIONS_DIR = DATA_DIR / "sessions"
MODELS_DIR = DATA_DIR / "models"
CLI_DIR = DATA_DIR / "cli"
EXPORTS_DIR = DATA_DIR / "exports"
CONFIG_PATH = ROOT / "config.json"

_lock = threading.RLock()

DEFAULTS: dict[str, Any] = {
    "library": {
        "resume": "uploaded",
        "project": "",
    },
    "api": {
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 0.6,
        "max_tokens": 420,
        "timeout": 90,
    },
    "audio": {
        "loopback_device": "",
        "mic_device": "",
        "capture_rate": 48000,
        "sample_rate": 16000,
        "block_ms": 30,
        "silence_ms": 650,
        "min_speech_ms": 300,
        "max_utterance_s": 30,
        "margin_db": 8.0,
        "floor_db": -52.0,
    },
    "asr": {
        "model": "small",
        "device": "cpu",
        "compute_type": "int8",
        "language": "zh",
        "beam_size": 1,
        "download_root": str(MODELS_DIR),
    },
    "ui": {
        "port": 8756,
        "always_on_top": True,
        "hotkey_toggle": "ctrl+alt+h",
        "hotkey_answer": "ctrl+alt+a",
        "hotkey_pause": "ctrl+alt+p",
    },
    "behavior": {
        "auto_answer": True,
        "debounce_s": 1.5,
        "context_turns": 6,
        "max_answer_chars": 240,
        "question_threshold": 3,
        "echo_similarity": 0.75,
        "echo_window_s": 3.5,
    },
    "mock": {
        "question_count": 10,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def ensure_dirs() -> None:
    for path in (
        DATA_DIR,
        KB_DIR,
        SESSIONS_DIR,
        MODELS_DIR,
        CLI_DIR / "interviewer",
        CLI_DIR / "candidate",
        EXPORTS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)
    readme = CLI_DIR / "README.txt"
    if not readme.exists():
        try:
            readme.write_text(
                "interviewer/：放简历、补充背景、岗位 JD（面试官侧可见）" + chr(10)
                + "candidate/：放项目材料（候选人侧可见，简历不会给候选人）" + chr(10)
                + "支持 PDF / DOCX / MD / TXT；对练页启动时会自动读取这两个目录。" + chr(10),
                encoding="utf-8",
            )
        except Exception:
            pass


def load_config() -> dict:
    ensure_dirs()
    with _lock:
        if not CONFIG_PATH.exists():
            save_config(DEFAULTS)
            return copy.deepcopy(DEFAULTS)
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception:
            raw = {}
        merged = _deep_merge(DEFAULTS, raw)
        return merged


def save_config(cfg: dict) -> None:
    ensure_dirs()
    with _lock:
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)


def update_config(current: dict, patch: dict) -> dict:
    merged = _deep_merge(current, patch or {})
    key = merged.get("api", {}).get("api_key", "")
    if key and key.startswith("****"):
        merged["api"]["api_key"] = current.get("api", {}).get("api_key", "")
    if key == "__clear__":
        merged["api"]["api_key"] = ""
    save_config(merged)
    return merged


def public_config(cfg: dict) -> dict:
    """给前端的状态，不返回明文 key。"""
    out = copy.deepcopy(cfg)
    key = out.get("api", {}).get("api_key", "")
    out["api"]["api_key"] = ""
    out["api"]["api_key_set"] = bool(key)
    if key:
        out["api"]["api_key_masked"] = "****" + key[-4:]
    return out
