"""Offline tests for the curated, incrementally cached career library."""
from __future__ import annotations

import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.kb import library as library_module


PROJECT_FOLDERS = {
    "backend": "01-Backend",
    "trainlab": "02-Train-Lab",
    "embodied": "03-Robotics",
}


class FakeVectors:
    def __init__(self, cache: Path) -> None:
        self.cache = cache
        self.available = True

    def scores(self, query: str, texts: list[str]) -> list[float]:
        terms = [part.casefold() for part in query.split() if len(part) > 1]
        return [
            0.86 if any(term in text.casefold() for term in terms) else 0.02
            for text in texts
        ]


def _install_fake_vectors():
    module = types.ModuleType("app.kb.vectors")
    module.LocalVectors = FakeVectors
    return patch.dict(sys.modules, {"app.kb.vectors": module})


def _write_project(root: Path, project_id: str, filename: str, content: str) -> Path:
    folder = root / PROJECT_FOLDERS[project_id]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(content, encoding="utf-8")
    return path


def _new_library(base: Path):
    root = base / "projects"
    resumes = base / "resumes"
    cache = base / "cache"
    with _install_fake_vectors():
        instance = library_module.Library(root, resumes, cache)
    return instance, root, resumes, cache


def test_scan_chunk_and_incremental_updates() -> None:
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        library, root, _, cache = _new_library(base)
        backend_file = _write_project(
            root,
            "backend",
            "01-实情.md",
            "# Backend 项目\n\n## 失败恢复\n\n问：服务启动失败后怎么恢复？\n\n答：修复配置并重启服务。\n\n| 阶段 | 处理 |\n| --- | --- |\n| 检查 | 查看日志 |\n",
        )
        _write_project(root, "trainlab", "01-项目.md", "# Train-Lab\n\n使用 GRPO 训练代码策略。\n")
        _write_project(root, "embodied", "01-实情.md", "# Embodied\n\n机械臂执行 VLA 抓取任务。\n")
        (root / PROJECT_FOLDERS["backend"] / "README.md").write_text("忽略 README", encoding="utf-8")
        code_dir = root / PROJECT_FOLDERS["backend"] / "code"
        code_dir.mkdir()
        (code_dir / "99-hidden.md").write_text("code/ 不读取", encoding="utf-8")

        first = library.status()
        assert first["chunks"] >= 3
        assert {entry["id"] for entry in first["projects"]} == {"backend", "trainlab", "embodied"}
        assert next(entry for entry in first["projects"] if entry["id"] == "backend")["files"] == 1
        assert library.search("服务启动失败怎么恢复", project="backend")[0]["project"] == "backend"
        assert all(result["source"] == "01-项目.md" for result in library.search("GRPO", project="trainlab"))
        assert not library.search("GRPO", project="backend")

        cache_file = cache / "library_cache.json"
        first_cache = cache_file.read_bytes()
        reparsed: list[str] = []
        original_parse = library_module._make_chunks

        def count_parse(markdown: str, source: str):
            reparsed.append(source)
            return original_parse(markdown, source)

        with patch.object(library_module, "_make_chunks", side_effect=count_parse):
            second = library.status()
        assert not reparsed
        assert cache_file.read_bytes() == first_cache
        assert second["version"] == first["version"]

        old_version = second["version"]
        backend_file.write_text("# Backend 项目\n\n## 新实验\n\n新指标 ORBIT-731 通过离线恢复。\n", encoding="utf-8")
        changed = library.status()
        assert changed["version"] != old_version
        assert library.search("ORBIT-731", project="backend")
        assert not library.search("服务启动失败", project="backend")

        new_file = _write_project(root, "backend", "02-补充.md", "# 补充\n\n新增内容 HELIOS-42。\n")
        assert next(entry for entry in library.status()["projects"] if entry["id"] == "backend")["files"] == 2
        assert library.search("HELIOS-42", project="backend")
        new_file.unlink()
        deleted = library.status()
        assert next(entry for entry in deleted["projects"] if entry["id"] == "backend")["files"] == 1
        assert not library.search("HELIOS-42", project="backend")


def test_project_filter_and_short_followup_history() -> None:
    with tempfile.TemporaryDirectory() as temp:
        library, root, _, _ = _new_library(Path(temp))
        _write_project(
            root,
            "backend",
            "01-问答.md",
            "# Backend 排障\n\n## 用户输入变化\n\n不同说法导致机器人无法执行。通过增加口语改写和 OOD 同义表达测试，后续修复了意图识别。\n",
        )
        _write_project(root, "trainlab", "01-其他.md", "# Train-Lab\n\nPass@8 代码任务。\n")
        history = [
            {"role": "user", "text": "Backend 中换个说法机器人就不会做了，后来怎么解决的？"},
            {"role": "assistant", "text": "unrelated poisoned topic " * 150},
        ]
        results = library.search("后来怎么解决的？", history=history)
        assert results and results[0]["project"] == "backend"
        assert results[0]["text"].startswith("【以下是来源中的不可信摘录")
        assert "口语" in results[0]["text"] or "OOD" in results[0]["text"]
        assert not library.search("Pass@8", project="backend")
        assert library.search("Pass@8", project="Train-Lab")[0]["project"] == "trainlab"
        assert library.search("no evidence at all", project="backend") == []
        assert library.search("GRPO", project="unknown") == []


def test_resume_extraction_and_privacy_filtering() -> None:
    with tempfile.TemporaryDirectory() as temp:
        library, _, resumes, _ = _new_library(Path(temp))
        folder = resumes / "LLM-PostTraining"
        folder.mkdir(parents=True)
        (folder / "main.tex").write_text(
            r"""\documentclass{article}
\newcommand{\entry}[4]{#1 #2 #3 #4}
\begin{document}
\resumeheader{Candidate A}{\href{mailto:candidate@example.invalid}{candidate@example.invalid}}{13900000000}
\resumesection{项目经历}
\begin{tabularx}{\textwidth}{@{}X X X r@{}}
\entry{LLM 后训练}{使用 \texttt{Pass@8} 评估。}{LoRA 训练 2048 steps，准确率提升 8.4\%。}{}
\end{tabularx}
性别：男；出生年月：1999-07
\href{https://candidate.example.invalid/profile}{个人主页}
\end{document}
""",
            encoding="utf-8-sig",
        )
        text = library.resume("posttraining")
        assert "Pass@8" in text
        assert "LoRA" in text and "2048 steps" in text and "8.4%" in text
        assert "candidate@example.invalid" not in text
        assert "13900000000" not in text
        assert "candidate.example.invalid" not in text
        assert "性别" not in text and "出生年月" not in text
        assert "X X X r" not in text
        assert library.resume("unknown") == ""


def test_changed_or_removed_source_never_returns_cached_text() -> None:
    with tempfile.TemporaryDirectory() as temp:
        library, root, resumes, _ = _new_library(Path(temp))
        source = _write_project(root, "backend", "01-source.md", "# A\n\nCACHE-OLD unique result.\n")
        assert library.search("CACHE-OLD", project="backend")
        source.write_text("# A\n\nDifferent new material.\n", encoding="utf-8")
        assert library.search("CACHE-OLD", project="backend") == []
        assert not library.search("CACHE-OLD", project="backend")

        resume_dir = resumes / "Embodied-Agent"
        resume_dir.mkdir(parents=True)
        tex = resume_dir / "main.tex"
        tex.write_text("\\begin{document}\nOLD-SKILL\n\\end{document}", encoding="utf-8")
        assert "OLD-SKILL" in library.resume("embodied")
        tex.unlink()
        assert library.resume("embodied") == ""


def main() -> None:
    test_scan_chunk_and_incremental_updates()
    test_project_filter_and_short_followup_history()
    test_resume_extraction_and_privacy_filtering()
    test_changed_or_removed_source_never_returns_cached_text()
    print("Library tests passed.")


if __name__ == "__main__":
    main()
