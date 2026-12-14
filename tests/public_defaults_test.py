"""No network, user archives, audio hardware or model calls are needed here."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import DEFAULTS
from app.kb import memory
from app.web.server import create_app
from library_rag_test import make_engine


def test_private_by_default() -> None:
    example = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    for cfg in (DEFAULTS, example):
        assert not cfg["api"]["api_key"]
        assert cfg["library"]["resume"] == "uploaded"
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
        data = Path(tmp)
        project = data / "projects/backend"
        project.mkdir(parents=True)
        (project / "REPORT.md").write_text("Synthetic cache_latency evidence.", encoding="utf-8")
        with patch.object(memory, "DATA_DIR", data), patch.object(memory, "gemini_sources") as g, \
                patch.object(memory, "codex_sources") as c:
            found = memory.trace({"question": "cache_latency"}, "backend")
            assert found["hits"][0]["kind"] == "report"
            g.assert_not_called()
            c.assert_not_called()


def test_loopback_origin() -> None:
    with TemporaryDirectory() as tmp:
        engine = make_engine(Path(tmp))
        try:
            app = create_app(engine, engine.bus, engine.kb)
            origin = "http://127.0.0.1:8756"
            with TestClient(app, base_url=origin) as client:
                assert client.get("/", headers={"origin": origin}).status_code == 200
                headers = {"origin": "https://untrusted.invalid"}
                assert client.get("/api/state", headers=headers).status_code == 403
                assert client.get("/", headers={"host": "untrusted.invalid"}).status_code == 403
                try:
                    with client.websocket_connect("/ws", headers=headers):
                        raise AssertionError("cross-origin WebSocket accepted")
                except WebSocketDisconnect as exc:
                    assert exc.code == 1008
        finally:
            engine.shutdown()


if __name__ == "__main__":
    test_private_by_default()
    test_loopback_origin()
    print("Public defaults OK")
