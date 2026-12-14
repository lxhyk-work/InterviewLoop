"""CLI 材料加载：两个 Agent 各自独立的目录/文件。"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.kb.library import Library

from app.kb.ingest import extract_text

log = logging.getLogger(__name__)

SUPPORTED = {".pdf", ".docx", ".md", ".markdown", ".txt"}


@dataclass
class Doc:
    path: Path
    text: str


@dataclass
class Materials:
    resume: str = ""
    bg: str = ""
    jd: str = ""
    materials: str = ""
    interviewer_files: list[str] = field(default_factory=list)
    candidate_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    library: Library | None = None
    project: str = ""
    references: dict[str, str] = field(default_factory=dict)

    def interviewer_ready(self) -> bool:
        return bool((self.resume or self.bg).strip())

    def candidate_ready(self) -> bool:
        return self.library is not None or bool(self.materials.strip())


def expand_paths(paths: list[str] | None) -> tuple[list[Path], list[str]]:
    """文件或目录都可以；目录递归收集支持的文档，跳过隐藏文件。"""
    files: list[Path] = []
    missing: list[str] = []
    for raw in paths or []:
        if not str(raw).strip():
            continue
        path = Path(raw).expanduser()
        if path.is_dir():
            for item in sorted(path.rglob("*")):
                if item.is_file() and not item.name.startswith(".") and item.suffix.lower() in SUPPORTED:
                    files.append(item)
        elif path.is_file():
            if path.suffix.lower() in SUPPORTED:
                files.append(path)
            else:
                missing.append(f"{path}（不支持的类型）")
        else:
            missing.append(f"{path}（不存在）")

    seen: set[str] = set()
    unique: list[Path] = []
    for item in files:
        key = str(item.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique, missing


def load_docs(files: list[Path]) -> tuple[list[Doc], list[str]]:
    docs: list[Doc] = []
    errors: list[str] = []
    for path in files:
        try:
            text = extract_text(path).strip()
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        if text:
            docs.append(Doc(path=path, text=text))
        else:
            errors.append(f"{path.name}: 没有提取到文字")
    return docs, errors


def _is_jd(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in ("jd", "职位", "岗位", "job"))


def _is_bg(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in ("bg", "背景", "备注", "background", "note"))


def _is_resume(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in ("简历", "resume", "cv"))


def build_materials(
    interviewer_paths: list[str],
    candidate_paths: list[str],
    resume_limit: int = 3500,
    bg_limit: int = 1500,
    jd_limit: int = 1200,
    material_limit: int = 1800,
    material_total: int = 8000,
) -> Materials:
    interviewer_files, missing_i = expand_paths(interviewer_paths)
    candidate_files, missing_c = expand_paths(candidate_paths)
    interviewer_docs, errors_i = load_docs(interviewer_files)
    candidate_docs, errors_c = load_docs(candidate_files)

    resume_parts: list[str] = []
    bg_parts: list[str] = []
    jd_parts: list[str] = []
    for doc in interviewer_docs:
        name = doc.path.name
        block = f"【{name}】\n{doc.text}"
        if _is_jd(name):
            jd_parts.append(block)
        elif _is_bg(name):
            bg_parts.append(block)
        else:
            resume_parts.append(block)

    material_parts: list[str] = []
    for doc in candidate_docs:
        material_parts.append(f"【{doc.path.name}】\n{doc.text[:material_limit]}")

    mat = Materials(
        resume="\n\n".join(resume_parts)[:resume_limit].strip(),
        bg="\n\n".join(bg_parts)[:bg_limit].strip(),
        jd="\n\n".join(jd_parts)[:jd_limit].strip(),
        materials="\n\n".join(material_parts)[:material_total].strip(),
        interviewer_files=[doc.path.name for doc in interviewer_docs],
        candidate_files=[doc.path.name for doc in candidate_docs],
        errors=missing_i + missing_c + errors_i + errors_c,
    )
    return mat


def summary_lines(mat: Materials) -> list[str]:
    lines = []
    if mat.resume:
        lines.append(f"简历/经历：{len(mat.resume)} 字")
    if mat.bg:
        lines.append(f"补充背景：{len(mat.bg)} 字")
    if mat.jd:
        lines.append(f"岗位 JD：{len(mat.jd)} 字")
    if mat.interviewer_files:
        lines.append("面试官可见文件：" + "、".join(mat.interviewer_files))
    else:
        lines.append("面试官可见文件：无")
    if mat.library is not None:
        lines.append("候选人逐题检索共享知识库：" + (mat.project or "自动识别项目"))
    elif mat.candidate_files:
        lines.append("候选人可见文件：" + "、".join(mat.candidate_files))
        lines.append(f"候选人材料：{len(mat.materials)} 字")
    else:
        lines.append("候选人可见文件：无")
    lines.append("角色隔离：面试官只看简历、背景、JD 和对话。项目证据仅供候选人和教练。")
    return lines
