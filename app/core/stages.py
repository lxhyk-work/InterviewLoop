from __future__ import annotations

import re

_MATH = re.compile(r"(?:qwen\s*2\.5[-_\s]*)?math[-_\s]*7b|数学[-_\s]*7b")
_INST = re.compile(r"(?:qwen\s*2\.5[-_\s]*)?7b[-_\s]*instruct|通用(?:底座|模型|版)?[-_\s]*(?:qwen\s*2\.5[-_\s]*)?7b|通用[-_\s]*(?:底座|模型|qwen\s*2\.5)")
_B3 = re.compile(r"(?<![a-z0-9.])(?:qwen\s*2\.5[-_\s]*)?3b(?![a-z0-9])")
_V2 = re.compile(r"(?<![a-z0-9])v2(?![a-z0-9])")
_V3 = re.compile(r"(?<![a-z0-9])v3(?![a-z0-9])")
_K32 = re.compile(r"(?<![a-z0-9])(?:32k|32768)(?![a-z0-9])")
_CMP = re.compile(r"对比|相比|相较|优于|弱于|强于|差于|切换|迁移|跨阶段|多阶段|不同(?:阶段|版本|模型)|\bvs\.?\b|\bversus\b")
_SEP = re.compile(r"对比|相比|切换|迁移|vs\.?|[,，;；。\n]")
_MTOK = re.compile(r"__m__")

_HINT = (
    "Train-Lab回答约束：1. 严格区分阶段（Math-7B v2/v3、通用Qwen2.5-7B-Instruct v2/32K、3B），禁止跨阶段因果推断或将跨版本/底座差异归因于单一变量或改动；"
    "2. 禁止编造或推断参考未明示的个人贡献、主导/独立实现身份、时间线或决策归属等未经证实的个人来源表述，仅据可核验引用事实作答；"
    "3. 先区分正确性基础奖励与超长扣分、组内奖励差异与梯度范数、old_lp 与关闭 LoRA 的 ref_lp。严格区分 max_model_len（推理引擎上下文窗口上限）与 max_seq_len（训练序列长度/截断上限），切勿混用、等价或互推。"
)
_MULTI_HINT = "当前参考含多阶段、对比或阶段未明片段，作答须先界定阶段边界，不得归因于单一处理。"


def _is_trainlab(ref: object) -> bool:
    return isinstance(ref, dict) and str(ref.get("project") or "").strip().lower() == "trainlab"


def _near(text: str, anchor: re.Pattern[str], tag: re.Pattern[str], other: re.Pattern[str]) -> bool:
    for m in anchor.finditer(text):
        right = text[m.end() : m.end() + 24]
        if (om := other.search(right)):
            right = right[: om.start()]
        raw = text[max(0, m.start() - 10) : m.start()]
        left = "" if other.search(raw) else _SEP.split(raw)[-1]
        if tag.search(f"{left} {right}"):
            return True
    return False


def _classify(ref: dict) -> tuple[str, bool]:
    low = "\n".join(v for k in ("section", "text") if isinstance(v := ref.get(k), str)).lower()
    nomath = _MATH.sub(" __m__ ", low)
    has_math, has_inst, has_3b = bool(_MATH.search(low)), bool(_INST.search(nomath)), bool(_B3.search(low))
    v2, v3, k32, cmp_ = (bool(p.search(low)) for p in (_V2, _V3, _K32, _CMP))
    stages: list[str] = []
    if has_math:
        mv2, mv3 = (_near(low, _MATH, _V2, _INST), _near(low, _MATH, _V3, _INST)) if has_inst else (v2, v3)
        mv1 = re.search(r"(?<![a-z0-9])v1(?![a-z0-9])", low) and not has_inst
        versions = [(mv1, "Math-7B v1"), (mv2, "Math-7B v2"), (mv3, "Math-7B v3")]
        stages.extend([s for ok, s in versions if ok] or ["Math-7B（版本未明）"])
    if has_inst:
        iv2, i32 = (_near(nomath, _INST, _V2, _MTOK), _near(nomath, _INST, _K32, _MTOK)) if has_math else (v2, k32)
        stages.append("通用Qwen2.5-7B-Instruct" + (" v2/32K" if iv2 and i32 else " v2" if iv2 else " 32K" if i32 else "（子阶段未明）"))
    elif k32 and not has_3b and not has_math:
        stages.append("32K（底座未明）")
    if has_3b:
        stages.append("3B")
    if len(stages) > 1:
        return f"多阶段（{' / '.join(stages)}） · 仅作对比", True
    if len(stages) == 1:
        return (f"{stages[0]}（含对比，不可归因于单一处理）", True) if cmp_ else (stages[0], "未明" in stages[0])
    if v2 and v3:
        return "多阶段（v2/v3，底座未明） · 仅作对比", True
    label = "阶段未明" + ("（仅见 v2）" if v2 else "（仅见 v3）" if v3 else "")
    return f"{label}{' · 仅作对比' if cmp_ else ''}", True


def annotate_refs(refs: list[dict], question: str = "") -> list[dict]:
    return [({**r, "stage": _classify(r)[0]} if _is_trainlab(r) else (dict(r) if isinstance(r, dict) else r)) for r in (refs or ())]


def stage_hint(question: str, refs: list[dict]) -> str:
    trainlab = [r for r in (refs or ()) if _is_trainlab(r)]
    if not trainlab:
        return ""
    res = [_classify(r) for r in trainlab]
    return f"{_HINT}{_MULTI_HINT}" if any(risk for _, risk in res) or len({s for s, _ in res}) > 1 else _HINT
