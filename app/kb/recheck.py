from __future__ import annotations
from collections import Counter
import hashlib
import json
from pathlib import Path
from app.kb import library, locate

_PROJECTS = frozenset({"backend", "trainlab", "embodied"})


def _has_marker(ref: object) -> bool:
    return (isinstance(ref, dict) and isinstance(ref.get("project"), str) and ref["project"] in _PROJECTS
            and isinstance(ref.get("source"), str) and bool(ref["source"].strip())
            and isinstance(ref.get("section"), str) and isinstance(ref.get("text"), str)
            and ref["text"].startswith(library._UNTRUSTED_PREFIX))


def _load(root: Path, ref: dict, cache: dict) -> tuple[list[dict], Counter[str]] | None:
    try:
        path = locate.managed_path(root, ref)
    except (OSError, ValueError):
        return None
    key = (str(path), ref["source"])
    if key not in cache:
        try:
            text = path.read_text(encoding="utf-8-sig")
            chunks = library._make_chunks(text, ref["source"])
            headings = Counter(m.group(2).strip() for ln in text.splitlines() if (m := library._HEADING.match(ln)))
            cache[key] = (chunks, headings)
        except (OSError, ValueError):
            cache[key] = None
    return cache[key]


def compare(root: Path, sources: list[dict], cache: dict | None = None) -> dict:
    root, cache = Path(root), ({} if cache is None else cache)
    prefix = library._UNTRUSTED_PREFIX

    changed, blocked, out, issues = False, False, [], []
    for ref in sources or ():
        if not _has_marker(ref):
            out.append(dict(ref) if isinstance(ref, dict) else ref)
            continue
        sec = ref["section"].strip()
        label = f"{ref['project']}/{ref['source']}#{sec}" if sec else f"{ref['project']}/{ref['source']}"
        loaded, msg = _load(root, ref, cache), ""
        if loaded is None:
            msg = f"引用文件缺失或无法读取：{label}"
        else:
            chunks, headings = loaded
            h_count = headings[sec]
            sec_chunks = [c for c in chunks if str(c.get("section", "")).strip() == sec]
            exact = [c for c in sec_chunks if prefix + c["text"] == ref["text"]]
            if h_count > 1:
                msg = f"存在重复标题，无法唯一定位：{label}"
            elif len(exact) == 1:
                out.append(dict(ref))
                continue
            elif h_count == 1 and len(sec_chunks) == 1:
                c = sec_chunks[0]
                body = str(c.get("text", ""))
                text = body if not prefix or body.startswith(prefix) else prefix + body
                out.append({**ref, "source": c.get("source", ref["source"]), "section": c.get("section", ref["section"]), "line": c.get("line", ref.get("line")), "text": text})
                changed = True
                continue
            else:
                msg = f"章节包含多个分块，无法自动替换：{label}" if h_count == 1 and len(sec_chunks) > 1 else f"未找到唯一匹配的章节内容：{label}"
        blocked = True
        out.append(dict(ref))
        if msg not in issues:
            issues.append(msg)
    payload = json.dumps(out, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return {"changed": changed or blocked, "blocked": blocked, "sources": out, "issues": issues, "version": hashlib.sha256(payload.encode("utf-8")).hexdigest()}
