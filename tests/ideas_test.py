import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import dialog, methods
from app.kb import ideas

SECRET = "PRIVATE_SOURCE_DO_NOT_LEAK_991"
KEYS = ("topic", "objection", "experiment", "criterion", "revisit", "question", "related")
TURN = {
    "kind": "live", "round": 1, "answer_by": "user", "ts": "2026-01-01T00:00:00Z",
    "question": "Why choose bootstrap over asymptotic variance?",
    "answer": "Bootstrap avoids normality assumptions on small samples.",
    "sources": [{"text": SECRET}],
}
ATOM = (
    '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>'
    "<id>http://arxiv.org/abs/2601.12345v1</id><published>2026-01-10T00:00:00Z</published>"
    "<updated>2026-01-15T00:00:00Z</updated><title>Adaptive Resampling</title>"
    "<summary>Analysis of resampling estimators.</summary></entry></feed>"
).encode("utf-8")

class FakeLLM:
    def __init__(self, responses=None):
        self.calls, self.responses = [], list(responses or [])

    def complete(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.responses.pop(0) if self.responses else "test reply"

def _summary(topic="Resampling: Bias-Check!"):
    return {
        "topic": topic, "objection": "Small sample bias",
        "experiment": "Compare bootstrap vs jackknife", "criterion": "Coverage error < 0.02",
        "revisit": "Correlated observations", "question": "Does block bootstrap help?",
        "related": "Efron 1979",
    }

def test_ideas_store():
    orig = ideas.IDEAS
    with tempfile.TemporaryDirectory() as td:
        ideas.IDEAS = Path(td) / "ideas.db"
        try:
            h0 = [{"role": "reviewer", "text": "Initial critique"}]
            r1 = ideas.put("trainlab", "sess_1", 0, _summary(), h0)
            assert r1["id"] and not r1["duplicate"]
            ideas.set_state(r1["id"], "deferred")
            r2 = ideas.put("trainlab", "sess_2", 2, _summary("  resampling   bias check "), h0)
            assert r2["id"] == r1["id"] and r2["duplicate"]
            item = ideas.get_idea(r1["id"])
            assert item["state"] == "deferred" and len(item["origins"]) == 2
            assert "sess_1" in str(item["origins"]) and "sess_2" in str(item["origins"])
            r3 = ideas.put("backend", "sess_3", 0, _summary(), h0)
            assert r3["id"] != r1["id"] and not r3["duplicate"]
            before = len(item["history"])
            ideas.append(r1["id"], "candidate note", "reviewer note")
            hist = ideas.get_idea(r1["id"])["history"]
            assert len(hist) > before and "candidate note" in str(hist) and "reviewer note" in str(hist)
            assert {x["id"] for x in ideas.list_ideas()} == {r1["id"], r3["id"]}
        finally:
            ideas.IDEAS = orig
    assert ideas.IDEAS == orig

def test_dialog():
    llm = FakeLLM()
    assert dialog.reply(llm, TURN, [], "What about block bootstrap?") == "test reply"
    seen = str(llm.calls)
    assert len(llm.calls) == 1 and TURN["question"] in seen and TURN["answer"] in seen and SECRET not in seen
    roles = ["reviewer", "candidate", "reviewer", "candidate"]
    llm_a, saved = FakeLLM(["r1", "c1", "r2", "c2"]), []
    ex = dialog.auto_exchange(llm_a, TURN, [], lambda: False, lambda *a: saved.append(a))
    assert len(ex) == 4 and [e["role"] for e in ex] == roles and all(e.get("text") for e in ex)
    assert len(llm_a.calls) == 4 and saved and SECRET not in str(llm_a.calls)
    llm_r = FakeLLM(["r2_new", "c2_new"])
    res = dialog.auto_exchange(llm_r, TURN, list(ex[:2]), lambda: False, lambda *a: saved.append(a))
    assert len(res) == 4 and [e["role"] for e in res] == roles and res[:2] == ex[:2]
    assert len(llm_r.calls) == 2 and SECRET not in str(llm_r.calls)
    llm_s = FakeLLM([json.dumps(_summary())])
    sm = dialog.summarize(llm_s, TURN, ex)
    assert isinstance(sm, dict) and all(isinstance(sm.get(k), str) and sm[k] for k in KEYS)
    assert SECRET not in str(llm_s.calls)

def test_methods_lookup():
    urls, bad_urls = [], []
    res = methods.lookup("resampling", fetch=lambda u: urls.append(u) or ATOM)
    assert res["status"] == "found" and len(urls) == 1
    url = res.get("url") or (res.get("items") or res.get("results") or [{}])[0].get("url", "")
    assert "arxiv.org/abs/2601.12345" in url
    assert methods.lookup("memory", fetch=lambda _: b"bad xml")["status"] == "pending"
    for bad in ("", "   ", "!!!", SECRET):
        try:
            out = methods.lookup(bad, fetch=lambda u: bad_urls.append(u) or b"")
        except ValueError:
            continue
        assert out.get("status") != "found"
    assert not bad_urls

def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()

if __name__ == "__main__":
    main()
