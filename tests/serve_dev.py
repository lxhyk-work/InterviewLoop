"""开发/联调用的无窗口服务启动器（不打开悬浮窗，不写配置文件）。

运行： .venv\\Scripts\\python.exe tests\\serve_dev.py --port 8799 --fake-api http://127.0.0.1:8801/v1
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app.config import DATA_DIR, load_config  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import Engine  # noqa: E402
from app.kb.store import KBStore  # noqa: E402
from app.web.server import create_app  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8799)
    parser.add_argument("--fake-api", type=str, default="")
    args = parser.parse_args()

    cfg = load_config()
    if args.fake_api:
        cfg["api"].update({"base_url": args.fake_api, "api_key": "sk-fake-local", "model": "fake-flash"})
    kb = KBStore(DATA_DIR / "kb")
    kb.load()
    bus = EventBus()
    engine = Engine(cfg, bus, kb)
    app = create_app(engine, bus, kb)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
