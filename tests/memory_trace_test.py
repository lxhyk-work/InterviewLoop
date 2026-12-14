"""Offline project archive, trace endpoint and privacy regression tests."""
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import zstandard
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.kb import inbox, memory
from app.web.review import review_routes, turn_hash


def field(number: int, value: bytes) -> bytes:
    def varint(i: int) -> bytes:
        return bytes([i]) if i < 128 else bytes([128 | (i & 127)]) + varint(i >> 7)
    return varint(number * 8 + 2) + varint(len(value)) + value


def make_gemini(home: Path, root: Path) -> None:
    g = home / ".gemini/antigravity"
    (g / "conversations").mkdir(parents=True)
    with closing(sqlite3.connect(g / "conversation_summaries.db")) as summary:
        summary.execute("CREATE TABLE conversation_summaries(conversation_id, workspace_uris, step_count)")
        for folder in [root, root.parent / "backend", root.parent / "embodied"]:
            uid = str(uuid4())
            uri = folder.as_uri().replace(":/", "%3A/") if sys.platform == "win32" else folder.as_uri()
            uri = uri.replace("file%3A/", "file:/")
            summary.execute("INSERT INTO conversation_summaries VALUES (?,?,4)", (uid, json.dumps([uri])))
            with closing(sqlite3.connect(g / "conversations" / (uid + ".db"))) as db:
                db.execute("CREATE TABLE steps(idx, step_type, step_payload)")
                message = "采用方案甲的理由" if folder == root else "外部项目禁止混入"
                if folder != root:
                    db.execute("INSERT INTO steps VALUES (?,?,?)", (2, 14, field(19, field(2, message.encode()))))
                    db.commit()
                    continue
                db.executemany("INSERT INTO steps VALUES (?,?,?)", [
                    (2, 14, field(19, field(2, message.encode()))),
                    (4, 15, field(20, field(1, b"visible hypothesis") + field(3, b"PRIVATE_THOUGHT"))),
                    (5, 132, field(140, field(1, b"PRIVATE_ARGS") + field(2, field(1,
                        b"[RL step 1/1] eval kept=5/13\nAPI_KEY=NO_STORE loss=0.7")))),
                    (6, 14, b"\x9a\x01\x7fbroken"),
                    (7, 101, field(19, field(2, b"UNRELATED_CONTEXT"))),
                ])
                db.commit()
        summary.commit()


def make_codex(home: Path, root: Path) -> None:
    codex = home / ".codex"
    (codex / "sessions").mkdir(parents=True)
    path = codex / "sessions" / "rollout.jsonl"
    with closing(sqlite3.connect(codex / "state_5.sqlite")) as db:
        db.execute("CREATE TABLE threads(id, rollout_path, cwd)")
        db.execute("INSERT INTO threads VALUES ('a', ?, ?)", (str(path), str(root)))
        db.commit()
    records = [
        ("session_meta", {"cwd": str(root), "id": "xyz12345"}),
        ("response_item", {"type": "message", "role": "user", "content": "当时先做了小批量筛选"}),
        ("response_item", {"type": "message", "role": "developer", "content": "INTERNAL_RULE"}),
        ("response_item", {"type": "message", "role": "assistant", "phase": "commentary", "content": "NOT_FINAL"}),
        ("response_item", {"type": "function_call_output", "output": "[RL step 1/6] kept=8/13"}),
    ]
    text = "\n".join(json.dumps({"type": t, "payload": data}) for t, data in records)
    path.with_suffix(".jsonl.zst").write_bytes(zstandard.ZstdCompressor().compress(text.encode()))


def test_trace() -> None:
    with TemporaryDirectory() as tmp:
        home = Path(tmp)
        root = home / "projects" / "trainlab"
        root.mkdir(parents=True)
        (root.parent / "backend").mkdir()
        (root.parent / "embodied").mkdir()
        make_gemini(home, root)
        make_codex(home, root)
        (root / "train.py").write_text("n_sample = max_attempts + prompts_per_step", encoding="utf-8")
        (root / "secrets.md").write_text("FORBIDDEN", encoding="utf-8")
        db = home / "cache/test.db"
        turn = {"kind": "duel", "round": 2, "answer": "记不清", "answer_by": "user",
                "question": "如何核算有效组 5/13 和 8/13？",
                "sources": [{"project": "trainlab", "text": "5/13 和 8/13"}]}
        def lookup(item: dict, project: str) -> dict:
            return memory.trace(item, project, home=home, db=db)

        class Engine:
            def session_detail(self, sid: str) -> dict:
                return {"review_turns": [turn]}

        app = FastAPI()
        app.include_router(review_routes(Engine()))
        body = dict(index=0, fingerprint=turn_hash(turn), project="trainlab")
        origin = "http://127.0.0.1"
        with TestClient(app, base_url=origin) as client:
            def call(base: str = origin, **kw) -> dict:
                return client.post("/api/sessions/test/trace", headers={"Origin": base}, json={**body, **kw}).json()
            original = memory.trace
            with patch("app.web.review.trace", side_effect=lambda t, p: original(t, p, home=home, db=db)):
                assert not call("https://example.org")["ok"]
                assert not call(fingerprint="stale")["ok"]
                assert not call(project="../other")["ok"]
                assert not db.exists()
                result = call()
                assert result["ok"] and result["stats"]["failed"] == 0, result
                answers = result["hits"]
                assert "5/13" in answers[0]["text"] and "8/13" in answers[1]["text"], answers
                assert all(set(h) == {"kind", "ref", "text"} for h in answers)
                assert call()["stats"]["updated"] == 0
                with patch.object(inbox, "INBOX", home / "inbox.db"), patch.object(inbox, "_revision", return_value="v1"):
                    assert not inbox.linked_proposals("test")
                    suggestion = "待核实 " + answers[0]["ref"] + " " + answers[0]["text"]
                    saved = client.post("/api/sessions/test/drafts", json={
                        "target": "kb:trainlab", "index": 0, "fingerprint": body["fingerprint"],
                        "suggestion": suggestion,
                    }).json()
                    assert saved["state"] == "pending" and not saved["source_files_changed"]
                    assert inbox.linked_proposals("test")[0]["suggestion"] == suggestion
        with closing(sqlite3.connect(db)) as conn:
            text = "\n".join(row[0] for row in conn.execute("SELECT text FROM chunks"))
            assert "方案甲" in text and "小批量筛选" in text and "visible hypothesis" in text
            for needle in ["PRIVATE_", "INTERNAL_RULE", "NOT_FINAL", "UNRELATED_CONTEXT",
                           "外部项目", "NO_STORE", "FORBIDDEN", "broken"]:
                assert needle not in text, needle
        assert not lookup(turn, "backend")["hits"]
        assert not (root / "knowledge.md").exists()
        (root / "train.py").unlink()
        assert lookup(turn, "trainlab")["stats"]["removed"] == 1


if __name__ == "__main__":
    test_trace()
    print("memory_trace_test OK")
