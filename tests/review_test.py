import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.review import attach_review


def _duel(role: str, text: str, rd: int, ts: str, actor: str = "user", assisted: bool = False, **kw) -> dict:
    return {"role": role, "text": text, "round": rd, "ts": ts, "actor": actor, "assisted": assisted, **kw}


def test_live_mock_and_inline_sources() -> None:
    data = {"qa": [
        {"question": "Q1", "answer": "A1", "ts": "10:00:01", "sources": [{"text": "inline"}]},
        {"question": "Q2", "answer": "A2", "ts": "10:00:02"},
    ], "mock": [
        {"question": "M1", "answer": "A", "score": 8, "verdict": "good", "ts": "10:00:03", "sources": [{"text": "m"}], "actor": "user", "assisted": False},
        {"question": "M2", "answer": "B", "score": 7, "verdict": "ok", "ts": "10:00:04", "sources": [], "actor": "user", "assisted": True},
        {"question": "M3", "answer": "C", "score": 6, "verdict": "fair", "ts": "10:00:05", "sources": [], "assisted": True},
    ], "duel": []}
    ev = [{"kind": "live", "ts": "10:00:02", "question": "Q2", "sources": [{"text": "ev-live"}]}]
    assert attach_review(data, ev) is data
    turns = data["review_turns"]
    assert [t["kind"] for t in turns] == ["live", "live", "mock", "mock", "mock"]
    assert [t["answer_by"] for t in turns] == ["ai", "ai", "user", "assisted", "unknown"]
    assert [t["sources"] for t in turns[:3]] == [[{"text": "inline"}], [{"text": "ev-live"}], [{"text": "m"}]]
    assert data["qa"][1]["sources"] == [{"text": "ev-live"}] and turns[0]["ts"] == "10:00:01"
    assert turns[2]["score"] == 8 and turns[2]["verdict"] == "good"


def test_duel_pairing_and_actors() -> None:
    data = {"qa": [], "mock": [], "duel": [
        _duel("candidate", "Intro", 0, "10:01:00"), _duel("interviewer", "Ask 1", 1, "10:01:01", "ai"),
        _duel("candidate", "Ans 1", 1, "10:01:02", "user", True), _duel("interviewer", "Ask 2", 2, "10:01:03", "ai"),
        _duel("candidate", "Orphan 3", 3, "10:01:04", "ai", True), _duel("interviewer", "Ask 4", 4, "10:01:05", "ai"),
    ]}
    turns = attach_review(data, [])["review_turns"]
    assert [(t["round"], t["question"], t["answer"], t["answer_by"]) for t in turns] == [
        (0, "", "Intro", "user"), (1, "Ask 1", "Ans 1", "assisted"),
        (2, "Ask 2", "", "unknown"), (3, "", "Orphan 3", "ai"), (4, "Ask 4", "", "unknown"),
    ]
    assert all(t["kind"] == "duel" and t["sources"] == [] for t in turns)


def test_evidence_id_and_legacy_duel_restore() -> None:
    data = {"qa": [
        {"question": "Dup?", "answer": "A", "ts": "10:02:00", "evidence_id": "id-1"},
        {"question": "Dup?", "answer": "B", "ts": "10:02:00", "evidence_id": "id-2"},
    ], "mock": [], "duel": [
        _duel("interviewer", "DQ1", 1, "10:02:01", "ai"), _duel("candidate", "DA1", 1, "10:02:02"),
        _duel("candidate", "DA2", 2, "10:02:03", sources=[{"text": "keep"}]),
    ]}
    ev = [
        {"kind": "live", "evidence_id": "id-2", "ts": "10:02:00", "question": "Dup?", "sources": [{"text": "S2"}]},
        {"kind": "live", "evidence_id": "id-1", "ts": "10:02:00", "question": "Dup?", "sources": [{"text": "S1"}]},
        {"kind": "duel", "role": "candidate", "ts": "10:02:02", "round": 1, "sources": [{"text": "D1"}]},
        {"kind": "duel", "role": "candidate", "ts": "10:02:03", "round": 2, "sources": [{"text": "override"}]},
    ]
    turns = attach_review(data, ev)["review_turns"]
    expected = [[{"text": "S1"}], [{"text": "S2"}], [{"text": "D1"}], [{"text": "keep"}]]
    assert [t["sources"] for t in turns] == expected == [x["sources"] for x in (data["qa"][0], data["qa"][1], data["duel"][1], data["duel"][2])]


def test_duplicate_seconds_and_malformed_evidence() -> None:
    data = {"qa": [
        {"question": "Same", "answer": "1", "ts": "10:03:00"}, {"question": "Same", "answer": "2", "ts": "10:03:00"},
        {"question": "IdOnly", "answer": "3", "ts": "10:03:01", "evidence_id": "missing"}, {"question": "BadEv", "answer": "4", "ts": "10:03:02"},
    ], "mock": [], "duel": [_duel("candidate", "Amb", 1, "10:03:03")]}
    ev = [
        {"kind": "live", "ts": "10:03:00", "question": "Same", "sources": [{"text": "no-dup"}]},
        {"kind": "live", "ts": "10:03:01", "question": "IdOnly", "sources": [{"text": "no-fallback"}]},
        {"kind": "live", "ts": "10:03:02", "question": "BadEv", "sources": "not-a-list"},
        {"kind": "duel", "role": "candidate", "ts": "10:03:03", "round": 1, "sources": [{"text": "amb1"}]},
        {"kind": "duel", "role": "candidate", "ts": "10:03:03", "round": 1, "sources": [{"text": "amb2"}]},
        {}, {"kind": "live", "ts": "10:03:04", "question": "NullEv", "sources": None},
    ]
    turns = attach_review(data, ev)["review_turns"]
    assert all(t["sources"] == [] for t in turns) and all(not x.get("sources") for x in data["qa"] + data["duel"])


def test_reopen_snapshots() -> None:
    import tempfile
    from app.core.session import Session
    from library_rag_test import make_engine

    with tempfile.TemporaryDirectory() as directory:
        engine = make_engine(Path(directory))
        try:
            session = Session(engine.sessions_root, "duel")
            refs = [{"source": "example.md", "text": "original"}]
            engine._duel_add_turn(session, "interviewer", "Q?", 1)
            engine._duel_add_turn(session, "candidate", "A", 1, "user", refs)
            refs[0]["text"] = "changed"
            engine._duel_add_turn(session, "interviewer", "Q?", 2)
            engine._duel_add_turn(session, "candidate", "B", 2, "ai", refs)
            engine.library = None
            rows = engine.session_detail(session.id)["review_turns"]
            assert [r["answer_by"] for r in rows] == ["user", "ai"]
            assert [r["sources"][0]["text"] for r in rows] == ["original", "changed"]

            legacy = Session(engine.sessions_root, "mock")
            legacy.add_mock({"question": "Q", "answer": "old"})
            old = engine.session_detail(legacy.id)["review_turns"][0]
            assert old["answer_by"] == "unknown" and not old["sources"]

            engine.llm.complete = lambda *args, **kwargs: '{"score": 0}'
            engine._retrieve_evidence = lambda *args, **kwargs: []
            engine.mock_evaluate("Question", "first")
            engine.mock_evaluate("Question", "retry", assisted=True)
            attempts = engine.session_detail(engine.mock_session.id)["review_turns"]
            assert [a["answer_by"] for a in attempts] == ["user", "assisted"]
            assert attempts[0]["score"] == 0
        finally:
            engine.shutdown()


def main() -> None:
    test_live_mock_and_inline_sources()
    test_duel_pairing_and_actors()
    test_evidence_id_and_legacy_duel_restore()
    test_duplicate_seconds_and_malformed_evidence()
    test_reopen_snapshots()
    print("OK: review turns, evidence matching, actor labels and session reload")


if __name__ == "__main__":
    main()
