"""HTTP / WebSocket 层冒烟测试（不需要音频设备与 API Key）。

运行： .venv\\Scripts\\python.exe tests\\server_smoke.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import DEFAULTS  # noqa: E402
from app.core.bus import EventBus  # noqa: E402
from app.core.engine import Engine  # noqa: E402
from app.kb.store import KBStore  # noqa: E402
from app.web.server import create_app  # noqa: E402


def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    kb = KBStore(tmp / "kb")
    kb.load()
    bus = EventBus()
    engine = Engine(DEFAULTS.copy(), bus, kb, sessions_root=tmp / "sessions")
    app = create_app(engine, bus, kb)

    try:
        with TestClient(app) as client:
            page = client.get("/")
            assert page.status_code == 200 and "面试助手" in page.text, page.status_code
            print("  [OK] 首页与静态资源可访问")

            state = client.get("/api/state").json()
            assert state["config"]["api"]["api_key"] == ""
            assert "devices" in state and "kb" in state
            assert state["status"]["running"] is False
            print("  [OK] /api/state 返回配置（已脱敏）、设备、资料库、状态")

            resume = (
                "候选人乙 简历\n求职方向：数据分析\n项目：用户增长分析平台，使用 SQL + Python，"
                "把日报产出时间从 3 小时降到 12 分钟，DAU 提升 9%。\n技能：SQL、Python、Tableau。"
            ).encode("utf-8")
            upload = client.post("/api/kb/upload", files={"file": ("候选人乙-简历.txt", resume, "text/plain")}).json()
            assert upload["ok"] and upload["item"]["is_resume"], upload
            entry_id = upload["item"]["id"]
            items = client.get("/api/kb").json()["items"]
            assert len(items) == 1
            print("  [OK] 资料上传：自动识别简历、入库成功")

            preview = client.get(f"/api/kb/{entry_id}/preview").json()
            assert preview["ok"] and "用户增长" in preview["text"]
            print("  [OK] 资料预览正常")

            cleared = client.delete("/api/kb").json()
            assert cleared["ok"] and client.get("/api/kb").json()["items"] == []
            print("  [OK] 清空全部资料接口正常")

            with client.websocket_connect("/ws") as ws:
                hello = ws.receive_json()
                assert hello["type"] == "hello" and hello["status"]["running"] is False
            print("  [OK] WebSocket 握手与状态推送正常")

            err = client.post("/api/mock/prepare", json={"jd": "数据分析师", "count": 6}).json()
            assert err["ok"] is False and "API Key" in err["message"], err
            print("  [OK] 未配置 Key 时，模拟出题返回可读错误而不是崩溃")

            start = client.post("/api/capture/start").json()
            if start["ok"]:
                stop = client.post("/api/capture/stop").json()
                assert stop["ok"]
                print("  [OK] 采集启停接口可用（本机设备已实际打开）")
            else:
                print(f"  [!!] 采集启动失败（不影响接口测试）：{start.get('message')}")

            sessions = client.get("/api/sessions").json()["items"]
            print(f"  [OK] 会话列表接口正常（{len(sessions)} 条）")
            if sessions:
                sid = sessions[0]["id"]
                detail = client.get(f"/api/sessions/{sid}").json()
                assert detail["ok"]
                export = client.get(f"/api/sessions/{sid}/export")
                assert export.status_code == 200
                print("  [OK] 会话详情与 Markdown 导出正常")

            bad = client.get("/api/sessions/..%2F..%2Fetc")
            assert bad.status_code in (400, 404) or bad.json().get("ok") is False
            print("  [OK] 会话 ID 做了路径校验")
    finally:
        engine.shutdown()
    print("服务层冒烟测试全部通过。")


if __name__ == "__main__":
    main()
