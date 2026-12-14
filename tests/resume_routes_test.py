from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

for _p in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.kb.library import Library
import app.web.resume as resume_mod
from resume_preview_test import _setup_library


def test_resume_routes() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        kb_doc, res_dir = root / "kb" / "02-Train-Lab" / "01-demo.md", root / "res"
        for d in (kb_doc.parent, res_dir):
            d.mkdir(parents=True, exist_ok=True)
        kb_orig = "# 缓存\n## 指标\n缓存命中率达到 65%。\n"
        kb_doc.write_text(kb_orig, encoding="utf-8")
        _, emb_raw, llm_raw = _setup_library(str(res_dir))
        emb_path, llm_path = Path(emb_raw), Path(llm_raw)
        emb_orig, llm_orig = emb_path.read_text(encoding="utf-8"), llm_path.read_text(encoding="utf-8")
        lib = Library(root / "kb", res_dir, root / "cache")
        lib.vectors = None
        api = FastAPI()
        api.include_router(resume_mod.resume_routes(SimpleNamespace(library=lib)))
        client = TestClient(api)
        now = [1000.0]


        def get_lines(direction: str) -> dict:
            r = client.get("/api/resume/lines", params={"direction": direction})
            assert r.status_code == 200
            d = r.json()
            assert d["ok"] is True and len(d["items"]) == 1 and d["version"]
            it = d["items"][0]
            assert isinstance(it["line"], int) and it["text"] and isinstance(it.get("title"), str)
            return d

        def make_req() -> dict:
            d = get_lines("embodied")
            f = client.post("/api/resume/facts", json={"query": "缓存命中率", "project": "trainlab"})
            assert f.status_code == 200
            fd = f.json()
            assert fd["ok"] is True and fd["items"] and "65%" in fd["items"][0]["text"] and fd["items"][0]["id"]
            return {"direction": "embodied", "line": d["items"][0]["line"], "replacement": "缓存命中率达到 65%。", "fact_id": fd["items"][0]["id"], "confirmed": True, "version": d["version"]}

        def post_preview(payload: dict) -> dict:
            r = client.post("/api/resume/preview", json=payload)
            assert r.status_code == 200
            return r.json()

        with client, patch.object(resume_mod, "monotonic", lambda: now[0]), patch.object(resume_mod.latex, "compile_copy", return_value={"ok": True, "pages": 1, "message": "ok"}):
            get_lines("posttraining")
            req = make_req()
            assert client.post("/api/resume/preview", json={**req, "replacement": "缓存命中率达到 75%。"}).status_code == 400
            assert client.post("/api/resume/preview", json={**req, "confirmed": False}).status_code == 400
            with patch.object(resume_mod.latex, "compile_copy", return_value={"ok": False, "pages": 0, "message": "bad"}):
                bj = post_preview(req)
                assert bj["compiled"] is False and bj["pages"] == 0 and bj["message"] == "bad" and not bj["download"]
            ok = post_preview(req)
            assert ok["ok"] is True and ok["diff"] and ok["compiled"] is True and ok["pages"] == 1 and ok["message"] == "ok" and ok["download"]
            assert emb_path.read_text(encoding="utf-8") == emb_orig and llm_path.read_text(encoding="utf-8") == llm_orig
            dl = client.get(ok["download"])
            assert dl.status_code == 200 and "embodied-review.tex" in dl.headers.get("content-disposition", "")
            assert b"65\\%" in dl.content and "缓存命中率达到".encode("utf-8") in dl.content
            stale_hits = lib.search("缓存命中率", project="trainlab", k=5)
            kb_doc.write_text(kb_orig + "\n补充\n", encoding="utf-8")
            assert client.post("/api/resume/preview", json=req).status_code == 400 and client.get(ok["download"]).status_code == 400
            with patch.object(lib, "search", return_value=stale_hits):
                query = {"query": "缓存命中率", "project": "trainlab"}
                assert client.post("/api/resume/facts", json=query).status_code == 400
            kb_doc.write_text(kb_orig, encoding="utf-8")
            req2 = make_req()
            dl2 = post_preview(req2)["download"]
            emb_path.write_text(emb_orig + "\n% edit\n", encoding="utf-8")
            assert client.post("/api/resume/preview", json=req2).status_code == 400 and client.get(dl2).status_code == 400
            emb_path.write_text(emb_orig, encoding="utf-8")
            req3 = make_req()
            dl3 = post_preview(req3)["download"]
            now[0] += 901.0
            assert client.get(dl3).status_code == 400 and client.post("/api/resume/preview", json=req3).status_code == 400
            assert emb_path.read_text(encoding="utf-8") == emb_orig and llm_path.read_text(encoding="utf-8") == llm_orig


def main() -> None:
    test_resume_routes()


if __name__ == "__main__":
    main()
