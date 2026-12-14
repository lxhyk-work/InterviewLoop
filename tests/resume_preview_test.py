import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.kb.resume_preview import candidates, compile_copy, preview

EMBODIED_ITEM = r"\item \textbf{Demo} \enspace 测试得分 \textbf{60\%}。"
LLM_ITEM = r"\item \textbf{Align} \enspace 评测提升 \textbf{12\%}。"

def _tex(item: str) -> str:
    return "\\documentclass{article}\n\\begin{document}\n\\section{Projects}\n\\begin{itemize}\n" + item + "\n\\end{itemize}\n\\end{document}\n"

def _setup_library(tmp: str):
    root = Path(tmp)
    emb, llm = root / "Embodied-Agent" / "main.tex", root / "LLM-PostTraining" / "main.tex"
    for path, item in ((emb, EMBODIED_ITEM), (llm, LLM_ITEM)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_tex(item), encoding="utf-8")
    return SimpleNamespace(resumes_root=root), emb, llm

def _expect_rejected(fn, *args):
    try:
        res = fn(*args)
    except (ValueError, KeyError, FileNotFoundError, RuntimeError):
        return
    assert isinstance(res, dict) and res.get("ok") is False, f"expected rejection: {res!r}"

def test_candidates_and_preview():
    with tempfile.TemporaryDirectory() as tmp:
        library, emb, llm = _setup_library(tmp)
        orig_emb, orig_llm = emb.read_bytes(), llm.read_bytes()
        cands = candidates(library, "embodied")
        assert isinstance(cands, list) and cands
        target = next((c for c in cands if "Demo" in c.get("title", "")), cands[0])
        assert isinstance(target["line"], int) and target["line"] >= 1 and "Demo" in target["title"]
        fact = "记录显示完成评测，得分 65%。"
        res = preview(library, "embodied", target["line"], "完成评测，得分 65%。", fact)
        assert isinstance(res, dict) and res.get("diff") and isinstance(res.get("tex"), bytes)
        tex_text = res["tex"].decode("utf-8")
        assert r"\item" in tex_text and r"\textbf{Demo}" in tex_text
        assert "完成评测" in tex_text and "65" in tex_text
        _expect_rejected(preview, library, "embodied", target["line"], "完成评测，得分 165%。", fact)
        _expect_rejected(preview, library, "embodied", target["line"], "得分 75%。", fact + "计划达到 75%。")
        _expect_rejected(preview, library, "bad-direction", target["line"], "完成评测，得分 65%。", fact)
        assert emb.read_bytes() == orig_emb and llm.read_bytes() == orig_llm

def test_compile_copy_failure():
    sample = _tex(EMBODIED_ITEM).encode("utf-8")
    for which_val in (None, "/fake/xelatex"):
        with patch("shutil.which", return_value=which_val), patch("subprocess.run", side_effect=OSError("no compiler")):
            res = compile_copy(sample)
        assert res["ok"] is False and isinstance(res["message"], str) and res["message"]
        assert "pages" in res and not res["pages"]

def main():
    test_candidates_and_preview()
    test_compile_copy_failure()

if __name__ == "__main__":
    main()
