from __future__ import annotations

from decimal import Decimal
import difflib
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from app.kb.library import _is_link_or_reparse, _latex_render

_DIRECTIONS = {"embodied": "Embodied-Agent", "posttraining": "LLM-PostTraining"}
_MAX_LEN = 300
_STRUCT_RE = re.compile(r"\\(?:begin|end)\b")
_ITEM_RE = re.compile(r"^([ \t]*\\item[ \t]+(?:\\textbf\{((?:[^{}]|\{[^{}]*\})+)\}[ \t]*\\enspace(?:[ \t]+|(?![A-Za-z])))?)(.*)$")
_MATH_RE = re.compile(r"\$\$|\$[^$\r\n]*[=<>+\-*/^_\\][^$\r\n]*\$|\$[A-Za-z][^$\r\n]*\$")
_NUM_RE = re.compile(r"(?<![\d.])(?:\d+(?:,\d{3})*(?:\.\d+)*|\.\d+)%?")
_OVERFULL_RE = re.compile(r"(?i)overfull\s+\\[hv]box[^\r\n]*")
_VENUES_RE = re.compile(r"(?i)\b(?:neurips|icml|iclr|cvpr|iccv|eccv|acl|emnlp|aaai|icra|iros|rss|corl|siggraph|kdd|nature|science)\b")
_TENTATIVE_RE = re.compile(
    r"(?i)\b(?:plan(?:s|ning|ned)?\s+(?:to|on)|(?:i|we)\s+plan|will|going\s+to|intend(?:s|ing|ed)?\s+to|"
    r"aim(?:s|ing)?\s+to|hope(?:s|ing)?\s+to|expect(?:s|ed|ing)?\s+to|propos(?:e|ed|ing)\s+to|try(?:ing)?\s+to|"
    r"upcoming|tentative(?:ly)?|future\s+work|next\s+steps?|tbd|todo|wip|in\s+progress|not\s+yet|might|"
    r"would\s+like\s+to|to\s+be\s+(?:done|implemented|built|tested|evaluated|added|explored|deployed|completed|determined|released|verified))\b|"
    r"计划|打算|(?<!数据)准备|预计|预期|将要|将会|即将|未来|后续计划|下一步|待完成|待实现|待验证|暂定|有望|拟(?:实现|开发|搭建|引入|采用|推进)"
)
_ACHIEVEMENTS = (
    re.compile(r"(?i)\b(?:sota|state[- ]of[- ]the[- ]art|industry[- ]leading|world[- ]leading|best[- ]in[- ]class)\b|业界领先|行业领先|国际领先|国内领先|全球领先|达到最优"),
    re.compile(r"(?i)\b(?:published|accepted|oral|spotlight|best\s+paper|first[- ]author|co[- ]first)\b|发表|录用|顶会|顶刊|一作|共同一作|最佳论文"),
    re.compile(r"(?i)\b(?:award(?:ed|s)?|prize|winner|won|champion|(?:gold|silver|bronze)\s+medal|(?:first|1st)\s+place|top[- ]?1\b|rank(?:ed)?\s*#?1)\b|获奖|奖项|第一名|冠军|金牌|银牌|铜牌|一等奖|特等奖|榜首"),
    re.compile(r"(?i)\b(?:patents?|patented)\b|专利|软著"),
    re.compile(r"(?i)\b(?:open[- ]?sourc(?:e|ed|ing)|github\s+stars?)\b|开源|星标"),
    re.compile(r"(?i)\b(?:production(?:ized)?|in\s+production|live\s+traffic|commercial(?:ized)?|million|billion|revenue|profit)\b|生产环境|全量上线|规模化上线|线上部署|商用|商业化|营收|利润|百万|千万|亿级"),
    re.compile(r"(?i)\b(?:led\s+(?:a\s+|the\s+)?team|team\s+lead|tech\s+lead|founded|co[- ]?founded)\b|带队|主导团队|负责团队|创立|联合创立"),
    re.compile(r"(?i)\b(?:outperform(?:ed|ing|s)?|surpass(?:ed|ing|es)?|beat(?:ing)?|breakthrough)\b|超越|突破"),
    re.compile(r"(?i)\b(?:doubl(?:e|ed|ing)|tripl(?:e|ed|ing)|quadrupl(?:e|ed|ing)|halv(?:e|ed|ing)|order\s+of\s+magnitude)\b|翻倍|倍增|减半|数量级"),
)
_TEX_ESCAPE = str.maketrans({"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&", "#": r"\#", "%": r"\%", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"})


def _resolve_tex(library, direction: str) -> tuple[str, Path, str]:
    folder = _DIRECTIONS.get(direction) if isinstance(direction, str) else None
    if not folder:
        raise ValueError(f"Unsupported direction: {direction!r}")
    root = Path(library.resumes_root)
    dir_path, tex_path = root / folder, root / folder / "main.tex"
    for path in (root, dir_path, tex_path):
        if _is_link_or_reparse(path):
            raise ValueError(f"Refusing link or reparse point: {path}")
    if not tex_path.is_file():
        raise FileNotFoundError(f"Managed resume not found: {tex_path}")
    root_res, tex_res = root.resolve(), tex_path.resolve()
    if tex_res.parent != (root_res / folder) or not tex_res.is_relative_to(root_res):
        raise ValueError("Resolved resume path escapes managed root.")
    return direction, tex_path, f"{folder}/main.tex"


def _read_tex(path: Path) -> tuple[bytes, bytes, list[str]]:
    raw = path.read_bytes()
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    return raw, bom, raw[len(bom):].decode("utf-8").splitlines(keepends=True)


def _parse_items(lines: list[str]) -> dict[int, tuple[str, str, str]]:
    has_doc = any(not ln.lstrip().startswith("%") and r"\begin{document}" in ln for ln in lines)
    in_body, items = not has_doc, {}
    for idx, raw_line in enumerate(lines, 1):
        content = raw_line.rstrip("\r\n")
        if has_doc and not content.lstrip().startswith("%"):
            if r"\begin{document}" in content:
                in_body = True
                continue
            if r"\end{document}" in content:
                in_body = False
                continue
        if not in_body or _STRUCT_RE.search(content):
            continue
        m = _ITEM_RE.match(content)
        if m and m.group(3).strip():
            items[idx] = (m.group(1), m.group(2) or "", m.group(3))
    return items


def _extract_numbers(text: str) -> set[tuple[object, bool]]:
    norm = re.sub(r"(?<=\d)\s+%", "%", re.sub(r"百分之(\d+(?:\.\d+)?)", r"\1%", text.replace("％", "%")))
    nums: set[tuple[object, bool]] = set()
    for tok in _NUM_RE.findall(norm):
        pct = tok.endswith("%")
        raw = (tok[:-1] if pct else tok).replace(",", "")
        nums.add((raw if raw.count(".") > 1 else Decimal(raw), pct))
    return nums


def _validate_and_escape(replacement: str, fact: str) -> str:
    if not isinstance(replacement, str) or not isinstance(fact, str):
        raise ValueError("Replacement and fact must be strings.")
    if "\n" in replacement or "\r" in replacement:
        raise ValueError("请填写单行文本。")
    rep, src = replacement.strip(), fact.strip()
    if not rep or not src:
        raise ValueError("Replacement and fact must be non-blank.")
    if len(rep) > _MAX_LEN:
        raise ValueError("单条限 300 字。")
    if "\\" in rep or _MATH_RE.search(rep):
        raise ValueError("请填写纯文本，不能包含 LaTeX 命令。")
    if _TENTATIVE_RE.search(rep):
        raise ValueError("计划和待验证想法不能作为已完成成果。")
    src = " ".join(part for part in re.split(r"[。！？；\n]|(?<=\.)\s+", src)
                   if not _TENTATIVE_RE.search(part) and part.strip())
    if not src:
        raise ValueError("所选段落只有计划或待验证内容，请更换依据。")
    if not _extract_numbers(rep).issubset(_extract_numbers(src)):
        raise ValueError("改写中的数字或百分比缺少对应的原文依据。")
    if not {v.lower() for v in _VENUES_RE.findall(rep)}.issubset({v.lower() for v in _VENUES_RE.findall(src)}):
        raise ValueError("Replacement claims a venue unsupported by fact.")
    if any(pat.search(rep) and not pat.search(src) for pat in _ACHIEVEMENTS):
        raise ValueError("所选证据不支持该成果表述。")
    return rep.translate(_TEX_ESCAPE)


def candidate_snapshot(library, direction: str) -> tuple[list[dict], str]:
    """Bind the line choices to the exact bytes the user reviewed."""
    _, tex_path, _ = _resolve_tex(library, direction)
    raw, _, lines = _read_tex(tex_path)
    out = []
    for idx, (_, title_raw, body) in _parse_items(lines).items():
        text = _latex_render(body).strip()
        if text:
            out.append({"line": idx, "text": text, "title": _latex_render(title_raw).strip() if title_raw else ""})
    return out, hashlib.sha256(raw).hexdigest()


def candidates(library, direction: str) -> list[dict]:
    return candidate_snapshot(library, direction)[0]


def preview(library, direction: str, line: int, replacement: str, fact: str) -> dict:
    direction, tex_path, rel = _resolve_tex(library, direction)
    raw, bom, lines = _read_tex(tex_path)
    items = _parse_items(lines)
    if not isinstance(line, int) or isinstance(line, bool) or line not in items:
        raise ValueError(f"Line {line} is not an editable \\item body line.")
    prefix, _, _ = items[line]
    escaped = _validate_and_escape(replacement, fact)
    orig_line = lines[line - 1]
    old = orig_line.rstrip("\r\n")
    eol = orig_line[len(old):]
    new = prefix + escaped
    new_lines = list(lines)
    new_lines[line - 1] = new + eol
    diff = "\n".join(difflib.unified_diff([l.rstrip("\r\n") for l in lines], [l.rstrip("\r\n") for l in new_lines], fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=1))
    return {"direction": direction, "sha256": hashlib.sha256(raw).hexdigest(), "old": old, "new": new, "diff": diff, "tex": bom + "".join(new_lines).encode("utf-8")}


def compile_copy(tex: bytes, run=None, *, font_dir: Path | None = None) -> dict:
    if not isinstance(tex, (bytes, bytearray)) or not tex:
        return {"ok": False, "message": "Empty TeX content.", "pages": 0}
    tectonic = shutil.which("tectonic")
    if not tectonic:
        return {"ok": False, "message": "未找到 Tectonic，不能验证排版。", "pages": 0}
    runner = run or subprocess.run
    kwargs: dict = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "timeout": 60, "shell": False}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    with tempfile.TemporaryDirectory(prefix="resume_preview_") as td:
        tmp = Path(td)
        if font_dir and font_dir.is_dir() and not _is_link_or_reparse(font_dir):
            (tmp / "fonts").mkdir()
            for name in ("NotoSerifSC-Regular.ttf", "NotoSerifSC-Bold.ttf"):
                font = font_dir / name
                if font.is_file() and not _is_link_or_reparse(font):
                    shutil.copyfile(font, tmp / "fonts" / name)
        tex_file, pdf_file = tmp / "main.tex", tmp / "main.pdf"
        tex_file.write_bytes(bytes(tex))
        kwargs["cwd"] = str(tmp)
        try:
            proc = runner([tectonic, "--untrusted", "--only-cached", "--keep-logs", "--outdir", str(tmp), str(tex_file)], **kwargs)
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": "编译超时，请检查本地环境。", "pages": 0}
        except OSError as exc:
            return {"ok": False, "message": f"Tectonic failed: {exc}", "pages": 0}
        logs = "\n".join((s.decode("utf-8", "replace") if isinstance(s, bytes) else (s or "")) for s in (proc.stdout, proc.stderr))
        log_file = tmp / "main.log"
        if log_file.is_file():
            logs += "\n" + log_file.read_text("utf-8", errors="replace")
        if proc.returncode != 0:
            msg = next((ln.strip() for ln in logs.splitlines() if ln.lower().startswith("error:")), f"编译错误 {proc.returncode}")
            return {"ok": False, "message": msg, "pages": 0}
        if not pdf_file.is_file():
            return {"ok": False, "message": "PDF output was not created.", "pages": 0}
        try:
            import pdfplumber
            with pdfplumber.open(str(pdf_file)) as doc:
                pages = len(doc.pages)
        except Exception as exc:
            return {"ok": False, "message": f"PDF inspection failed: {exc}", "pages": 0}
        if pages != 1:
            return {"ok": False, "message": f"Expected exactly 1 PDF page, got {pages}.", "pages": pages}
        if m := _OVERFULL_RE.search(logs):
            return {"ok": False, "message": f"Layout overflow: {m.group(0).strip()}", "pages": pages}
        return {"ok": True, "message": "ok", "pages": 1}
