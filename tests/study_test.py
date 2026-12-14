from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import app.kb.study as study


def _turn(q: str, src: str) -> dict:
    return {
        "kind": "mock", "round": 1, "question": q, "answer": "orig",
        "answer_by": "user", "sources": [{"text": src}], "ts": "2026-01-01T00:00:00",
    }


def _due(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def test_study_core_and_persistence() -> None:
    orig = study.STUDY
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "study.db"
        study.STUDY = db
        try:
            turn = _turn("What is WAL?", "wal-v1")
            r1 = study.enqueue("s1", 0, turn, "projA")
            r2 = study.enqueue("s1", 0, turn, "projA")
            assert r1["id"] and r1["duplicate"] is False
            assert r2["id"] == r1["id"] and r2["duplicate"] is True
            turn["sources"][0]["text"] = "mutated"
            turn["sources"].append({"text": "extra"})

            cards = study.cards(project="projA", due_only=True)
            assert len(cards) == 1 and study.cards(project="other", due_only=True) == []
            c = cards[0]
            assert set(c) == {"id", "sid", "idx", "project", "question", "due", "stage"}
            assert "answer" not in c and "sources" not in c and c["stage"] == 0 and c["idx"] == 0

            cid = r1["id"]
            det = study.details(cid)
            assert det["sources"] == [{"text": "wal-v1"}] and det["attempts"] == []
            for actor in ("ai", "assisted"):
                assert study.record(cid, f"{actor}-ans", actor, True)["stage"] == 0
            for stage, days in ((1, 1), (2, 3), (3, 7), (4, 14)):
                det = study.record(cid, f"u-{stage}", "user", True)
                assert det["stage"] == stage and str(det["due"]).startswith(_due(days))
            assert all(x["id"] != cid for x in study.cards(due_only=True))
            assert any(x["id"] == cid and x["stage"] == 4 for x in study.cards(due_only=False))

            det = study.record(cid, "miss", "user", False)
            assert det["stage"] == 0 and str(det["due"]).startswith(_due(1)) and len(det["attempts"]) == 7
            last = det["attempts"][-1]
            assert {"actor", "answer", "passed", "created_at"} <= set(last)
            assert last["actor"] == "user" and not last["passed"] and last["created_at"]

            study.STUDY = Path(tmp) / "empty.db"
            assert study.cards(due_only=False) == []
            study.STUDY = db
            persisted = study.details(cid)
            assert persisted["sources"] == [{"text": "wal-v1"}] and len(persisted["attempts"]) == 7
        finally:
            study.STUDY = orig


def test_study_api() -> None:
    import fastapi.testclient
    from app.web.server import create_app
    from library_rag_test import make_engine

    orig = study.STUDY
    with tempfile.TemporaryDirectory() as tmp:
        study.STUDY = Path(tmp) / "study.db"
        engine = None
        try:
            engine = make_engine(Path(tmp))
            c1 = study.enqueue("s2", 0, _turn("Explain MVCC", "mvcc-src"), "p1")["id"]
            c2 = study.enqueue("s2", 1, _turn("Explain Raft", "raft-src"), "p1")["id"]
            client = fastapi.testclient.TestClient(create_app(engine, engine.bus, engine.kb))

            rb = client.post(f"/api/study/{c1}/reveal", json={"answer": "mine", "hint": False}).json()
            assert rb["ok"] is True and rb["token"] and rb["assisted"] is False
            assert rb["sources"] == [{"text": "mvcc-src"}] and isinstance(rb["attempts"], list)
            rcb = client.post(f"/api/study/{c1}/record", json={"token": rb["token"], "answer": "mine", "passed": True}).json()
            assert rcb["ok"] is True and rcb["stage"] == 1 and str(rcb["due"]).startswith(_due(1))
            rep = client.post(f"/api/study/{c1}/record", json={"token": rb["token"], "answer": "mine", "passed": True})
            assert rep.status_code >= 400 or not rep.json().get("ok")

            rev2 = client.post(f"/api/study/{c2}/reveal", json={"answer": "mine", "hint": False}).json()
            bad = client.post(f"/api/study/{c2}/record", json={"token": rev2["token"], "answer": "edited", "passed": True})
            assert (bad.status_code >= 400 or not bad.json().get("ok")) and study.details(c2)["stage"] == 0

            rev3 = client.post(f"/api/study/{c2}/reveal", json={"answer": "", "hint": True}).json()
            assert rev3["ok"] is True and rev3["assisted"] is True and rev3["token"]
            hrec = client.post(f"/api/study/{c2}/record", json={"token": rev3["token"], "answer": "after hint", "passed": True}).json()
            assert hrec["ok"] is True and hrec["stage"] == 0 and study.details(c2)["stage"] == 0

            lb = client.get("/api/study?due_only=false").json()
            assert lb["ok"] is True and {x["id"] for x in lb["items"]} >= {c1, c2}
            assert all("sources" not in x and "answer" not in x for x in lb["items"])
        finally:
            if engine is not None:
                engine.shutdown()
            study.STUDY = orig


def main() -> None:
    test_study_core_and_persistence()
    test_study_api()
    print("OK: study scheduling, persistence, hint and token checks")


if __name__ == "__main__":
    main()
