from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any
from app.kb.library import _HEADING, _NUMBERED_MD, _PROJECTS, _UNTRUSTED_PREFIX, _is_link_or_reparse, _make_chunks

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*\|")
_BLANK_SPLIT = re.compile(r"\r?\n(?:[ \t]*\r?\n)+")


def _check_entry(path: Path, is_dir: bool, label: str) -> None:
    try:
        st = path.lstat()
    except OSError as exc:
        raise ValueError(f"{label}不存在或无法访问") from exc
    if _is_link_or_reparse(path) or not (stat.S_ISDIR(st.st_mode) if is_dir else stat.S_ISREG(st.st_mode)):
        raise ValueError(f"{label}不安全或类型无效")


def managed_path(root: Path, ref: dict[str, Any]) -> Path:
    if not isinstance(root, (Path, str)) or not str(root) or not isinstance(ref, dict):
        raise ValueError("参数无效")
    root = Path(root)
    _check_entry(root, True, "根目录")
    project, source = ref.get("project"), ref.get("source")
    if not isinstance(project, str) or not isinstance(source, str):
        raise ValueError("引用中没有可定位的项目和文件")
    folder = {pid: f for pid, _, f in _PROJECTS}.get(project)
    if not folder or not source or source in (".", "..") or any(c in source for c in "/\\:\x00\r\n") or Path(source).name != source or not _NUMBERED_MD.fullmatch(source):
        raise ValueError("未知项目或不安全文件名")
    try:
        if folder not in os.listdir(root):
            raise ValueError("项目目录不存在")
        proj_dir = root / folder
        _check_entry(proj_dir, True, "项目目录")
        if source not in os.listdir(proj_dir):
            raise ValueError("目标文件不存在")
        path = proj_dir / source
        _check_entry(path, False, "目标文件")
        if path.stat().st_nlink != 1:
            raise ValueError("不支持硬链接")
        return path
    except OSError as exc:
        raise ValueError("定位文档失败") from exc


def locate(root: Path, ref: dict[str, Any]) -> dict[str, Any]:
    path = managed_path(root, ref)
    source = path.name
    section, line, ref_text = ref.get("section"), ref.get("line"), ref.get("text")
    if not section or type(line) is not int or line < 1 or not isinstance(ref_text, str):
        raise ValueError("引用字段缺失或格式无效")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("读取文档失败") from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("文件不是有效的 UTF-8 编码") from exc
    matches = [c for c in _make_chunks(text.replace("\r\n", "\n"), source) if c.get("source") == source
               and c.get("section") == section and c.get("line") == line and isinstance(c.get("text"), str) and _UNTRUSTED_PREFIX + c["text"] == ref_text]
    if len(matches) != 1:
        raise ValueError("引用证据已过期" if not matches else "引用切片不唯一，存在定位歧义")
    lines = text.splitlines(keepends=True)
    if line > len(lines):
        raise ValueError("引用行号超出范围")
    offsets, pos, in_code, headings, fence = [0], 0, [], [], None
    for i, raw_ln in enumerate(lines):
        pos += len(raw_ln)
        offsets.append(pos)
        s = raw_ln.rstrip("\r\n")
        if fence is not None:
            in_code.append(True)
            if re.match(rf"^\s{{0,3}}{re.escape(fence[0])}{{{fence[1]},}}\s*$", s):
                fence = None
        elif (fm := _FENCE.match(s)) and (fm.group(1)[0] == "~" or "`" not in s[fm.end():]):
            in_code.append(True)
            fence = (fm.group(1)[0], len(fm.group(1)))
        else:
            in_code.append(False)
            if hm := _HEADING.match(s):
                headings.append((i + 1, hm.group(2).strip()))
    h_lines = [ln for ln, t in headings if t == section]
    if len(h_lines) != 1:
        raise ValueError("未找到目标章节标题" if not h_lines else "存在多个同名标题，定位存在歧义")
    sec_line, next_h, idx = h_lines[0], next((ln for ln, _ in headings if ln > h_lines[0]), len(lines) + 1), line - 1
    cur = lines[idx].rstrip("\r\n")
    if not (sec_line < line < next_h) or not cur.strip() or _HEADING.match(cur):
        raise ValueError("目标行无效或不支持定位标题与空行")
    end_idx = next((j for j in range(idx + 1, len(lines)) if not (s := lines[j].rstrip("\r\n")).strip() or (not in_code[j] and _HEADING.match(s))), len(lines))
    blk = next((j + 1 for j in range(idx - 1, -1, -1) if not (s := lines[j].rstrip("\r\n")).strip() or (not in_code[j] and _HEADING.match(s))), 0)
    if in_code[idx] or cur.startswith(("    ", "\t")) or any(in_code[j] for j in range(idx, end_idx)):
        raise ValueError("不支持定位代码块")
    if any((t := lines[j].rstrip("\r\n")).lstrip().startswith("|") or _TABLE_SEP.match(t) for j in range(blk, end_idx)):
        raise ValueError("不支持定位表格")
    if idx != blk:
        raise ValueError("引用位于段落中间，请先人工核实")
    start, raw_end = offsets[idx], offsets[end_idx]
    end = raw_end - (2 if text[start:raw_end].endswith("\r\n") else 1 if text[start:raw_end].endswith(("\n", "\r")) else 0)
    old = text[start:end]
    if "\n".join(x.rstrip() for x in old.splitlines()).strip() not in matches[0]["text"]:
        raise ValueError("历史摘录未覆盖整段，请先核对原文")
    sec_body = "".join("\n" if in_code[j] else lines[j] for j in range(sec_line, next_h - 1))
    if [p.strip("\r\n") for p in _BLANK_SPLIT.split(sec_body)].count(old) > 1:
        raise ValueError("目标段落在章节中不唯一，定位存在歧义")
    return {"path": path, "sha256": hashlib.sha256(raw).hexdigest(), "old": old, "start": start, "end": end,
            "text": text, "bom": raw.startswith(b"\xef\xbb\xbf"), "newline": "\r\n" if "\r\n" in text else "\n"}
