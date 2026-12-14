from __future__ import annotations

import re

_TRANS = str.maketrans(
    "０１２３４５６７８９．％＋－＞＜＝～–ＫｋＢｂＭｍＧｇＴｔ",
    "0123456789.%+-><=~-KkBbMmGgTt",
)
_FW_COMMA_RE = re.compile(r"(?<=[０-９])，(?=[０-９]{3}(?![０-９]))")
_LIST_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:(?:[-*+]|#+)[ \t]+)?(?:\*\*)?(?:第[ \t]*)?\d{1,2}"
    r"(?:[.．:：](?!\d)|、(?!\d+、)|[)）]|[点步条项][ \t]*[:：、]?)(?:\*\*)?[ \t]*(?=\S)"
)
_LIST_INLINE_RE = re.compile(
    r"(?:\(\d{1,2}\)|（\d{1,2}）)[ \t]*(?=[^\s\)）.,%])"
    r"|(?<=[ \t;；:：,，。?!？！])(?:第[ \t]*)?\d{1,2}"
    r"(?:[、)）](?!\d)|[点步条项][ \t]*[:：、])[ \t]*(?=\S)"
)
_VAL = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?(?!\.\d)"
_UNIT = r"(?:[ \t]*(?:%|(?:[KMGTkmgt][Bb]|[KMBGTkmbgt])(?![A-Za-z])|[万亿]))?"
_ATOM = f"{_VAL}{_UNIT}"
_ATOM_RE = re.compile(rf"({_VAL})({_UNIT})")
_NUM_RE = re.compile(
    rf"(?:(?:>=|<=|[≥≤><])[ \t]*|±(?=\d)|(?<![A-Za-z0-9_.])[+\-](?=\d)|(?<![A-Za-z0-9_.]))"
    rf"{_ATOM}(?:[ \t]*[-~][ \t]*{_ATOM})*(?:\+(?!\d))?"
)
_PLACEHOLDER = "【待核数字】"
_WARN_PREFIX = "待核数字（含新方案参数）"


def answer_cautions(answer: str, refs: list[dict]) -> list[str]:
    """Suggest specific checks, never infer a person's experience from an AI reply."""
    notes = []
    if re.search(r"我(?:自己|亲自|独立|当时)?(?:定的|决定|整理|主导|负责|设定|编写|没做过|没跑过)", answer):
        notes.append("个人归属或实验经历需本人确认，项目文档只能说明记录了什么。")
    if not any(r.get("project") == "trainlab" for r in refs):
        return notes
    if re.search(r"参考策略|ref_lp|参考分布", answer, re.I) and re.search(
        r"(?:基座|底座)\s*(?:加|与|\+|＋)\s*(?:当前)?\s*LoRA", answer, re.I
    ) and not re.search(r"不是[^。]{0,10}(?:基座|底座)", answer):
        notes.append("对照 disable_lora 前后的两次前向，分别核实 old_lp 和 ref_lp 使用的权重。")
    if len(re.findall(r"\d+(?:\.\d+)?[%％]", answer)) >= 2:
        notes.append("核对两个版本的统计窗口和组合改动，区分相关性与因果关系。")
    return notes


def _norm_num(s: str) -> str:
    s = s.replace(",", "")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    head, dot, tail = s.partition(".")
    return f"{head.lstrip('0') or '0'}{dot}{tail}"


def _norm_token(s: str) -> str:
    s = re.sub(r"[ \t]+", "", s).replace("≥", ">=").replace("≤", "<=")
    return _ATOM_RE.sub(lambda m: _norm_num(m.group(1)) + m.group(2).upper(), s)


def _extract(text: str) -> list[tuple[int, int, str, str]]:
    if not text:
        return []
    work = _FW_COMMA_RE.sub(",", text).translate(_TRANS)
    work = _LIST_LINE_RE.sub(lambda m: " " * len(m.group(0)), work)
    work = _LIST_INLINE_RE.sub(lambda m: " " * len(m.group(0)), work)
    return [(m.start(), m.end(), text[m.start():m.end()], _norm_token(m.group(0))) for m in _NUM_RE.finditer(work)]


def _evidence_keys(evidence: list[str]) -> set[str]:
    joined = "\n".join(e for e in (evidence or []) if isinstance(e, str) and e)
    keys = {k for _, _, _, k in _extract(joined)}
    # A recorded bound supports citing its value, not reversing the inequality.
    return keys | {k.lstrip("<>=") for k in keys}


def unsupported_numbers(text: str, evidence: list[str]) -> list[str]:
    supported = _evidence_keys(evidence)
    return list(dict.fromkeys(raw for _, _, raw, key in _extract(text) if key not in supported))


def flag_summary(summary: dict[str, str], evidence: list[str]) -> dict[str, str]:
    out = dict(summary)
    supported = _evidence_keys(evidence)
    flagged: list[str] = []
    for field, val in out.items():
        if not isinstance(val, str) or not val:
            continue
        parts: list[str] = []
        pos = 0
        for start, end, raw, key in _extract(val):
            if key in supported:
                continue
            parts.extend((val[pos:start], _PLACEHOLDER))
            pos = end
            if raw not in flagged:
                flagged.append(raw)
        if parts:
            out[field] = "".join((*parts, val[pos:]))
    if flagged and isinstance(out.get("related"), str):
        warn = f"{_WARN_PREFIX}：{'、'.join(flagged)}"
        rel = out["related"]
        out["related"] = (f"{warn}；{rel}" if rel else warn)[:240]
    return out
