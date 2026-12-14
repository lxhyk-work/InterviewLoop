import sys
import tempfile
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from fastapi.testclient import TestClient
from app.kb import study
from app.kb.library import _UNTRUSTED_PREFIX, _make_chunks
from app.web.server import create_app
from library_rag_test import make_engine


def _texts(items: list) -> str:
    return "\n".join(x["text"] if isinstance(x, dict) else str(x) for x in items)


def _list_items(client: TestClient) -> dict:
    r = client.get("/api/study?due_only=false")
    assert r.status_code == 200 and r.json()["ok"] is True
    return {it["id"]: it for it in r.json()["items"]}


def test_recheck() -> None:
    orig = study.STUDY
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        study.STUDY = tmp / (Path(orig).name or "study.json")
        engine = None
        try:
            engine = make_engine(tmp)
            engine.library.root = tmp / "kb"
            doc = engine.library.root / "02-Train-Lab" / "01-demo.md"
            doc.parent.mkdir(parents=True, exist_ok=True)
            md = "# Demo\n## Cache\nAlpha original data.\n\n## Worker\nBeta worker data.\n"
            doc.write_text(md, encoding="utf-8")
            refs = [{**c, "project": "trainlab", "text": _UNTRUSTED_PREFIX + c["text"]} for c in _make_chunks(md, "01-demo.md")]
            ids = [study.enqueue("sid", i, {"question": "Q" + str(i), "sources": [ref]}, "trainlab")["id"] for i, ref in enumerate(refs)]
            assert len(ids) >= 2
            first_id = ids[0]
            rec = study.record(first_id, "my old answer", "user", True)
            assert rec["stage"] == 1
            client = TestClient(create_app(engine, engine.bus, engine.kb))
            before = _list_items(client)
            assert before[first_id]["stage"] == 1 and all(before[i]["changed"] is False for i in ids)
            doc.write_text(md.replace("Alpha", "Different"), encoding="utf-8")
            edited = _list_items(client)
            assert edited[first_id]["changed"] is True and all(edited[i]["changed"] is False for i in ids[1:])
            ch = client.post(f"/api/study/{first_id}/changes", json={})
            assert ch.status_code == 200
            cd = ch.json()
            assert cd["ok"] is True and cd["blocked"] is False and isinstance(cd["version"], str) and cd["version"]
            assert isinstance(cd["old"], list) and isinstance(cd["new"], list)
            assert "Alpha" in _texts(cd["old"]) and "Different" in _texts(cd["new"])
            stale = client.post(f"/api/study/{first_id}/accept", json={"version": cd["version"] + "-stale"})
            assert stale.status_code >= 400 or stale.json().get("ok") is False
            acc = client.post(f"/api/study/{first_id}/accept", json={"version": cd["version"]})
            assert acc.status_code == 200 and acc.json()["ok"] is True
            after = _list_items(client)
            assert after[first_id]["changed"] is False and after[first_id]["stage"] == 0
            assert after[first_id]["question"] != "Q0" and after[first_id]["question"].strip()
            det = study.details(first_id)
            assert det["versions"] and isinstance(det["versions"][0]["sources"], list)
            assert any("Alpha" in _texts(v["sources"]) for v in det["versions"]) and "Different" in _texts(det["sources"])
            assert any(a.get("answer") == "my old answer" for a in det["attempts"])
            doc.unlink()
            assert _list_items(client)[first_id]["changed"] is True
            ch2 = client.post(f"/api/study/{first_id}/changes", json={})
            assert ch2.status_code == 200 and ch2.json()["ok"] is True and ch2.json()["blocked"] is True
            rej = client.post(f"/api/study/{first_id}/accept", json={"version": ch2.json().get("version", "")})
            assert rej.status_code >= 400 or rej.json().get("ok") is False
        finally:
            if engine is not None:
                engine.shutdown()
            study.STUDY = orig


def main() -> None:
    test_recheck()
    print("OK: source drift, affected cards, re-testing and missing evidence")


if __name__ == "__main__": main()
