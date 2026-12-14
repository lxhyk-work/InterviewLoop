import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(Path(__file__).resolve().parent), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi.testclient import TestClient
import app.kb.inbox as inbox
from app.core.drafts import draft_for
from app.core.session import Session
from app.web.server import create_app
from library_rag_test import make_engine

SRC_LONG = [{"project": "embodied", "source": "01-demo.md", "section": "长程组合任务", "line": 3, "text": "长程组合任务"}]
SRC_NEUTRAL = [{"project": "embodied", "text": "视觉策略训练流程包括演示数据采集、离线训练与真机部署。"}]


def _turn(kind: str, rnd: int, q: str, a: str, sources: list[dict], **extra) -> dict:
    return {"kind": kind, "round": rnd, "question": q, "answer": a, "answer_by": "user", "sources": sources, "ts": "2026-01-01T00:00:00Z", **extra}


def test_draft_for_cases() -> None:
    d1 = draft_for(_turn("live", 1, "单任务开抽屉时成功率波动如何排查？", "单任务开抽屉主要排查末端位姿误差和抓手力控参数。", SRC_LONG))
    assert d1 and d1["category"] == "mismatch" and d1["target"] == "kb:embodied"
    d2 = draft_for(_turn("live", 2, "视觉策略训练流程中各模块收益如何？", "视觉策略训练流程整体效果有提升，但未做消融实验拆解各模块贡献。", SRC_NEUTRAL))
    assert d2 and d2["category"] == "verification" and d2["target"] == "kb:embodied"
    d3 = draft_for(_turn("live", 3, "真机部署延迟和吞吐是多少？", "采用半精度推理优化了真机部署延迟。", []))
    assert d3 and d3["category"] == "knowledge"
    d4 = draft_for(_turn("mock", 1, "介绍视觉策略训练流程。", "视觉策略训练流程就是采数据然后训练模型再部署。", SRC_NEUTRAL, score=42, verdict="表达偏散"))
    assert d4 and d4["category"] == "expression" and d4["target"] == "kb:embodied"
    assert draft_for(_turn("mock", 2, "介绍视觉策略训练流程。", "视觉策略训练流程涵盖演示数据采集、离线训练与真机闭环部署，各阶段指标清晰稳定。", SRC_NEUTRAL, score=96, verdict="回答完整")) is None


def test_drafts_api() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        engine = make_engine(d)
        orig_inbox, orig_get_lib = inbox.INBOX, inbox.get_library
        try:
            inbox.INBOX, inbox.get_library = d / "db", lambda: engine.library
            s = Session(engine.sessions_root, "mock")
            s.add_mock({
                "round": 1, "actor": "user", "score": 42, "verdict": "ok", "ts": "2026-01-01T00:00:00Z",
                "question": "单任务开抽屉时成功率波动如何排查？",
                "answer": "单任务开抽屉主要排查末端位姿误差和抓手力控参数。",
                "sources": SRC_LONG,
            })
            client = TestClient(create_app(engine, engine.bus, engine.kb))
            base = f"/api/sessions/{s.id}"
            r = client.get(base)
            assert r.status_code == 200 and len(r.json()["drafts"]) == 1
            dr = r.json()["drafts"][0]
            assert dr["index"] == 0 and dr["target"] == "kb:embodied" and dr["category"] == "mismatch"
            assert {"fingerprint", "suggestion", "state"} <= dr.keys() and dr["fingerprint"] and dr["suggestion"]
            p1 = client.post(base + "/drafts", json={"index": 0, "fingerprint": dr["fingerprint"], "target": "kb:embodied", "suggestion": "edited"})
            j1 = p1.json()
            assert p1.status_code == 200 and j1["ok"] is True and j1["id"] and j1["state"] and j1["duplicate"] is False
            p2 = client.post(base + "/drafts", json={"index": 0, "fingerprint": dr["fingerprint"], "target": "kb:embodied", "suggestion": "edited again"})
            j2 = p2.json()
            assert p2.status_code == 200 and j2["ok"] is True and j2["duplicate"] is True and j2["id"] == j1["id"]
            assert len(inbox.career_inbox()["items"]) == 1
            bad = client.post(base + "/drafts", json={"index": 0, "fingerprint": "bad-fp", "target": "kb:embodied", "suggestion": "x"})
            assert bad.status_code >= 400 or bad.json().get("ok") is False
            assert len(inbox.career_inbox()["items"]) == 1
            assert inbox.career_inbox()["items"][0]["suggestion"] == "edited"
            assert client.get(base).json()["drafts"][0]["state"] == "pending"
            blocked = client.post(base + "/revisions/locate", json={"proposal_id": j1["id"], "source_index": 0})
            assert blocked.status_code == 400 and "冲突" in blocked.json()["message"]
            man = client.post(base + "/suggestion", json={"target": "kb:embodied", "suggestion": "manual"})
            assert man.status_code == 200 and man.json().get("ok", True) is not False
            assert len(inbox.career_inbox()["items"]) == 2
        finally:
            inbox.INBOX, inbox.get_library = orig_inbox, orig_get_lib
            engine.shutdown()


def main() -> None:
    test_draft_for_cases()
    test_drafts_api()
    print('OK: draft signals, deduplication, conflicts and manual entry')


if __name__ == "__main__":
    main()
