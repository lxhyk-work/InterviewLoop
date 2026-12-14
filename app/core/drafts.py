import math
import re
from typing import Any

_PROJECTS = frozenset({"trainlab", "backend", "embodied"})
_SINGLE_RE = re.compile(r"单任务|单一任务|原子任务|single[-_\s]?task", re.I)
_LONG_RE = re.compile(r"长程|组合任务|长时域|多阶段|多步骤|复合任务|long[-_\s]?horizon|compositional|multi[-_\s]?stage|multi[-_\s]?step", re.I)
_V_CONFLICT_RE = re.compile(r"冲突|矛盾|不一致|不符|错位|张冠李戴|混淆|编造|mismatch|conflict|contradict|inconsistent|hallucinat", re.I)
_S_CONFLICT_RE = re.compile(r"口径不一致|说法不一致|相互矛盾|与原文不符|与文档不符|与证据不符|contradict|inconsistent|mismatch", re.I)
_IDK_RE = re.compile(r"不知道|不清楚|不了解|记不清|记不得|答不上来|说不上来|没印象|(?<![a-z])(?:don['’]?t know|do not know|no idea|idk|can['’]?t answer)(?![a-z])|(?:^|[，。！？、,.;；\s])(?:我|实在|确实|真|暂时)?不太?会(?:答|回答)?(?:$|[，。！？、,.;；\s])|我(?:实在|确实|真|暂时)?不太?会", re.I)
_VERIFY_RE = re.compile(r"没有做消融|未做消融|没做消融|缺[少乏]?消融|无消融|未验证|未经验证|尚未验证|待验证|没有对照|未做对照|没做对照|缺[少乏]?对照|无对照|缺少基线|没有基线|no ablation|without ablation|unverified|not verified|no control|without control", re.I)
_UNCLEAR_RE = re.compile(r"表达偏散|不够?清晰|不清楚|模糊|含糊|笼统|泛泛|啰嗦|冗长|散乱|零散|缺乏结构|结构不清|逻辑不清|重点不突出|表达不清|表达偏弱|表达待改进|不明确|偏抽象|偏弱|待改进|需澄清|待明确|(?<![a-z])(?:unclear|vague|ambiguous|rambling|unstructured|weak|verbose|fuzzy|poor)(?![a-z])", re.I)
_PROJ_RE = re.compile(r"(?<![a-z0-9])(train-?lab|backend|embodied)(?![a-z0-9])", re.I)
_SCORE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:/\s*100|分)?\s*$")


def _txt(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def _clip(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _parse_score(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if 0 <= raw <= 100 else None
    m = _SCORE_RE.match(raw) if isinstance(raw, str) else None
    return val if m and math.isfinite(val := float(m.group(1))) else None


def _parse_sources(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw[:32]):
        if isinstance(item, dict):
            lv = item.get("line")
            line = str(lv) if isinstance(lv, int) and not isinstance(lv, bool) else _txt(lv)
            src, sec, text = _txt(item.get("source")) or f"来源{idx + 1}", _txt(item.get("section")), _txt(item.get("text"))
            ref = f"{src}#{sec}" if sec else src
            proj = _txt(item.get("project")).lower()
            out.append({"ref": _clip(f"{ref}:L{line}" if line else ref, 48), "project": proj if proj in _PROJECTS else "", "text": text, "blob": f"{sec} {text}"})
    return out


def _target(q: str, sources: list[dict[str, str]]) -> str:
    sp = {s["project"] for s in sources if s["project"]}
    qp = {m.group(1).lower().replace("-", "") for m in _PROJ_RE.finditer(q)}
    pick = sp if len(sp) == 1 else ((sp & qp) if len(sp) > 1 else qp)
    if qp and sp and not qp.intersection(sp):
        return ""
    return f"kb:{next(iter(pick))}" if len(pick) == 1 else ""


def _refs(items: list[dict[str, str]]) -> str:
    return "、".join(s["ref"] for s in items[:3])


def _make(category: str, target: str, text: str) -> dict[str, str]:
    return {"category": category, "suggestion": _clip(text, 440), "target": target}


def draft_for(turn: dict) -> dict | None:
    if not isinstance(turn, dict) or not (q := _txt(turn.get("question"))):
        return None
    ans, verdict = _txt(turn.get("answer")), _txt(turn.get("verdict"))
    score, all_src = _parse_score(turn.get("score")), _parse_sources(turn.get("sources"))
    srcs = [s for s in all_src if s["text"]]
    tgt, q_s = _target(q, all_src), _clip(q, 70)
    scope = q if _SINGLE_RE.search(q) or _LONG_RE.search(q) else ans
    single, long = bool(_SINGLE_RE.search(scope)), bool(_LONG_RE.search(scope))
    singles = [s for s in srcs if _SINGLE_RE.search(s["blob"])]
    longs = [s for s in srcs if _LONG_RE.search(s["blob"])]
    projects = {s["project"] for s in srcs if s["project"]}
    explicit = {m.group(1).lower().replace("-", "") for m in _PROJ_RE.finditer(q)}
    conflict = _V_CONFLICT_RE.search(verdict) or any(_S_CONFLICT_RE.search(s["text"]) for s in srcs)
    prefix = f"「{q_s}」"
    if explicit and projects and not explicit.intersection(projects):
        return _make("mismatch", "", prefix + "问题与引用指向不同项目。请先核对来源，暂缓修改。")
    if single != long and (longs if single else singles):
        mixed = "检索结果包含两种任务" if singles and longs else "检索结果可能来自另一种任务"
        return _make("mismatch", tgt, prefix + mixed + "。请核对来源，区分单任务与长程组合任务的评测条件和结果。")
    if conflict:
        return _make("mismatch", tgt, prefix + "请核对来源与实验条件，查清分歧后再决定是否修订。")
    if turn.get("answer_by") == "ai" and ans and _IDK_RE.search(ans):
        return _make("verification", tgt, prefix + "AI 回答存在未确认细节。请核对随题来源，区分资料缺口和模型遗漏。")
    if not ans or _IDK_RE.search(ans):
        return _make("knowledge", tgt, prefix + "本轮未答清，请整理原理、一个项目实例和适用条件，之后独立复述。")
    if _VERIFY_RE.search(ans) or _VERIFY_RE.search(verdict):
        return _make("verification", tgt, prefix + "请核对已有对照或消融记录。列出仍需验证的变量、基线和指标，避免将推测写成结论。")
    if not srcs:
        return _make("knowledge", tgt, prefix + "未找到随题保存的证据。先复查检索范围，再决定是否补充原始记录。")
    if (score is not None and score < 70) or _UNCLEAR_RE.search(verdict):
        return _make("expression", tgt, prefix + f"对照{_refs(srcs)}，先给结论，再用一个例子说明个人贡献和取舍。")
    return None
