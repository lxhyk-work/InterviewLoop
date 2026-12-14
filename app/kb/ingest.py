"""简历/项目资料解析：PDF、DOCX、MD、TXT。"""
from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)


def extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".txt", ".md", ".markdown"):
        return _read_text_file(path)
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext == ".docx":
        return _extract_docx(path)
    raise ValueError(f"不支持的文件类型：{ext}（支持 PDF / DOCX / MD / TXT）")


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def looks_garbled(text: str) -> bool:
    """CID 字体或替换字符过多，说明提取结果不可用。"""
    if not text:
        return False
    bad = text.count("(cid:") + text.count("\ufffd")
    return bad >= 5 or (bad > 0 and bad / max(1, len(text)) > 0.002)


def _extract_pdf(path: Path) -> str:
    parts: list[str] = []
    try:
        import pdfplumber

        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ""
                if text.strip():
                    parts.append(text)
                for table in page.extract_tables() or []:
                    for row in table:
                        cells = [str(c).strip() for c in row if c]
                        if cells:
                            parts.append(" | ".join(cells))
    except Exception as exc:
        log.warning("pdfplumber 解析失败 %s: %s", path.name, exc)

    text = "\n".join(parts).strip()
    if text and not looks_garbled(text):
        return text
    if text:
        raise ValueError("PDF 字体编码异常，未能提取可读文字；请换一份可复制文字的 PDF")
    return ""


def _extract_docx(path: Path) -> str:
    try:
        import docx
    except Exception as exc:  # pragma: no cover
        raise ValueError("缺少 python-docx，请运行 start.bat 安装依赖") from exc

    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts).strip()
