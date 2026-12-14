"""入口：本地服务 + 置顶悬浮窗 + 全局快捷键。"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler

from app.config import DATA_DIR, ensure_dirs, load_config
from app.core.bus import EventBus
from app.core.engine import Engine
from app.kb.store import KBStore


def _setup_logging() -> None:
    ensure_dirs()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(RotatingFileHandler(DATA_DIR / "app.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8"))
    except Exception:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _pick_port(preferred: int) -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def _wait_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return True
        except OSError:
            time.sleep(0.15)
    return False


class Bridge:
    """暴露给前端 JS 的窗口操作。"""

    def __init__(self) -> None:
        self._win = None
        self.hidden = False

    def minimize(self) -> bool:
        if self._win:
            self._win.minimize()
        return True

    def hide(self) -> bool:
        if self._win:
            self._win.hide()
            self.hidden = True
        return True

    def close(self) -> bool:
        if self._win:
            self._win.destroy()
        return True


def _setup_hotkeys(engine: Engine, bridge: Bridge, bus: EventBus) -> None:
    try:
        import keyboard
    except Exception as exc:
        logging.getLogger(__name__).warning("全局快捷键不可用: %s", exc)
        bus.publish({"type": "toast", "level": "warn", "message": "全局快捷键注册失败，可用窗口按钮操作"})
        return

    ui = engine.cfg.get("ui", {})
    hotkey_toggle = ui.get("hotkey_toggle", "ctrl+alt+h")
    hotkey_answer = ui.get("hotkey_answer", "ctrl+alt+a")
    hotkey_pause = ui.get("hotkey_pause", "ctrl+alt+p")

    def toggle_window() -> None:
        win = bridge._win
        if not win:
            return
        try:
            if bridge.hidden:
                win.show()
                bridge.hidden = False
            else:
                win.hide()
                bridge.hidden = True
        except Exception:
            pass

    try:
        keyboard.add_hotkey(hotkey_toggle, toggle_window)
        keyboard.add_hotkey(hotkey_answer, engine.ask_manual)
        keyboard.add_hotkey(hotkey_pause, engine.toggle_pause)
        logging.getLogger(__name__).info("快捷键已注册：%s / %s / %s", hotkey_toggle, hotkey_answer, hotkey_pause)
    except Exception as exc:
        logging.getLogger(__name__).warning("注册快捷键失败: %s", exc)
        bus.publish({"type": "toast", "level": "warn", "message": f"快捷键注册失败：{exc}"})


def main() -> None:
    parser = argparse.ArgumentParser(description="面试助手")
    parser.add_argument("--web", action="store_true", help="不打开悬浮窗，改用浏览器")
    parser.add_argument("--port", type=int, default=0, help="指定端口")
    args = parser.parse_args()

    _setup_logging()
    log = logging.getLogger("app")
    cfg = load_config()

    bus = EventBus()
    kb = KBStore(DATA_DIR / "kb")
    kb.load()
    engine = Engine(cfg, bus, kb)
    from app.kb.shared import get_library

    engine.library = get_library()

    from app.web.server import create_app

    app = create_app(engine, bus, kb)

    port = args.port or _pick_port(int(cfg.get("ui", {}).get("port", 8756)))
    url = f"http://127.0.0.1:{port}/"

    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, timeout_graceful_shutdown=2)
    )
    server_thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    server_thread.start()
    if not _wait_port(port):
        log.error("本地服务启动失败")
        return
    log.info("本地服务已就绪: %s", url)

    webview = None
    if not args.web:
        try:
            import webview as _webview

            webview = _webview
        except Exception as exc:
            log.warning("pywebview 不可用，改用浏览器: %s", exc)

    if webview is None:
        webbrowser.open(url)
        log.info("已在浏览器打开，按 Ctrl+C 退出")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        engine.shutdown()
        return

    # 只有标题栏可拖动，避免整个窗口抢走点击
    webview.settings["DRAG_REGION_SELECTOR"] = ".titlebar"
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = False
    # WebView2 prompts for a destination when exporting a reviewed résumé.
    webview.settings["ALLOW_DOWNLOADS"] = True

    bridge = Bridge()
    window = webview.create_window(
        "InterviewLoop · 面试助手",
        url,
        width=460,
        height=780,
        min_size=(380, 560),
        frameless=True,
        easy_drag=False,
        on_top=bool(cfg.get("ui", {}).get("always_on_top", True)),
        resizable=True,
        background_color="#0d0f14",
        js_api=bridge,
    )
    bridge._win = window
    _setup_hotkeys(engine, bridge, bus)

    try:
        webview.start(debug=False)
    except Exception:
        log.exception("悬浮窗启动失败，降级为浏览器")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    finally:
        try:
            engine.shutdown()
        except Exception:
            pass
        try:
            server.should_exit = True
        except Exception:
            pass
        os._exit(0)


if __name__ == "__main__":
    main()
