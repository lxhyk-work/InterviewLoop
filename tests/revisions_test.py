"""Exercise the local approval path with synthetic, isolated project files."""
import hashlib
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app.core.session import Session
from app.kb import inbox, changes
from app.kb.library import Library
from app.web.server import create_app
from library_rag_test import make_engine


def test_approval() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = make_engine(root)
        library = Library(root / "kb", root / "resumes", root / "index")
        library.vectors = None
        engine.library = library
        folder = library.root / "02-Train-Lab"
        folder.mkdir(parents=True)
        file = folder / "01-demo.md"
        original = "# Demo\r\n## A\r\n缓存启用前统计命中率。\r\n\r\n另一段不变。\r\n".encode("utf-8-sig")
        file.write_bytes(original)
        question = "如何计算缓存命中率？"
        refs = library.search(question, project="trainlab")
        assert refs
        s = Session(engine.sessions_root, "mock")
        s.add_mock({"actor": "user", "question": question, "answer": "按次", "score": 50, "sources": refs})
        url = "/api/sessions/" + s.id
        try:
            with patch.object(inbox, "INBOX", root / "proposals.db"), patch.object(inbox, "get_library", return_value=library), \
                    patch.object(changes, "BACKUPS", root / "backups"), \
                    TestClient(create_app(engine, engine.bus, engine.kb), base_url="http://127.0.0.1") as client:
                def send(op: str, body: dict, origin: str = "http://127.0.0.1") -> dict:
                    return client.post(url + "/revisions/" + op, json=body, headers={"origin": origin}).json()

                draft = client.get(url).json()["drafts"][0]
                saved = client.post(url + "/drafts", json=draft).json()
                target = {"proposal_id": saved["id"], "source_index": 0}
                found = send("locate", target)
                assert found["ok"] and found["old"] == "缓存启用前统计命中率。", found
                assert found["sha256"] == hashlib.sha256(original).hexdigest()
                replacement = "缓存命中率按相同窗口的命中次数和请求总数计算。"
                body = dict(target, sha256=found["sha256"], replacement=replacement)
                preview = send("preview", body)
                assert replacement in preview["diff"] and file.read_bytes() == original
                assert not send("apply", {"token": preview["token"]}, "http://example.org")["ok"]
                file.write_bytes(original + b"new")
                assert not send("apply", {"token": preview["token"]})["ok"]
                assert file.read_bytes() == original + b"new"
                file.write_bytes(original)
                token = send("preview", body)["token"]
                with patch("app.kb.changes.os.replace", side_effect=OSError("simulate failure")), \
                        patch("app.web.review.log.exception") as failed:
                    assert not send("apply", {"token": token})["ok"]
                    failed.assert_called_once()
                assert file.read_bytes() == original
                token = send("preview", body)["token"]
                result = send("apply", {"token": token})
                assert result["ok"] and result["verified"], result
                assert not send("apply", {"token": token})["ok"]
                updated = file.read_bytes()
                assert updated == original.replace(found["old"].encode(), replacement.encode())
                assert replacement in library.search(question, project="trainlab")[0]["text"]
                assert found["old"] not in library.search(question, project="trainlab")[0]["text"]
                change = {"change_id": result["change_id"]}
                file.write_bytes(updated + b"external")
                assert not send("undo", change)["ok"]
                assert file.read_bytes() == updated + b"external"
                file.write_bytes(updated)
                assert send("undo", change)["ok"]
                assert file.read_bytes() == original
                assert not send("undo", change)["ok"]
        finally:
            engine.shutdown()


def main() -> None:
    test_approval()
    print("OK: session preview, consent, conflicts, failure, index refresh and undo")


if __name__ == "__main__":
    main()
