from __future__ import annotations

import re

VALID_FOCUS = frozenset({"事实核实", "技术深挖", "开放讨论"})
_DOMAIN_RE = re.compile(r"(?<![a-z])(?:grpo|tir|train[\s_-]*lab)(?![a-z])|tool[\s-]*integrated\s+reasoning|代码\s*rl|代码强化学习", re.I)
_UNCERTAIN_RE = re.compile(
    r"未记录|没有记录|未能确认|无法确认|不能确认|缺少记录|没有细讲|不太?(?:确定|记得|清楚|了解|熟)|记不太?清|不记得|忘了|忘记|不知道|没太?(?:关注|注意)|没(?:什么)?印象"
    r"|同事负责|别人负责|不是我负责|没做过|没接触|答不上来|说不清楚|印象模糊|想不起来"
    r"|(?<![a-z])(?:not sure|unsure|don'?t remember|can'?t recall|no idea|don'?t know|forgot|not familiar|hard to say)(?![a-z])",
    re.I,
)

_TOPICS: tuple[tuple[str, str, str, str], ...] = (
    ("sampling", "采样策略", "在生成采样阶段，你是如何设计采样策略和候选数量来平衡探索多样性与输出质量的？",
     r"有效组|有效训练组|组数|补采|分母|采样|温度|解码|多样性|候选数|探索|(?<![a-z])(?:sampl\w*|temperature|top[_-]?[pk]|decod\w*|diversity|group[\s-]*size)(?![a-z])"),
    ("eval", "评测与弱项", "五基准宏平均怎么计算，哪一项没有随整体提升？",
     r"评测|评估|基准|宏平均|弱项|薄弱|通过率|指标|榜单|泛化|过拟合|失分|(?<![a-z])(?:eval\w*|benchmarks?|macro|pass@\w+|metrics?|weak[\s-]*(?:results?|subsets?|tasks?|cases?))(?![a-z])"),
    ("rollout", "Rollout工程加速", "rollout 提速的计时边界是什么，如何区分采样与端到端耗时？",
     r"吞吐|并发|异步|批处理|推理加速|加速|长尾|延迟|调度|显存|空等|工程优化|(?<![a-z])(?:rollouts?|speed[\s-]*up|throughput|latenc\w*|async\w*|batch\w*|vllm|sglang|kv[\s-]*cache)(?![a-z])"),
    ("stability", "RL训练稳定性", "在 RL 训练过程中出现策略不稳定、熵变化异常或奖励利用倾向时，你如何定位并稳定训练？",
     r"乱码|截断|稳定|崩塌|崩溃|发散|奖励黑客|奖励利用|震荡|波动|长度爆炸|策略退化|梯度爆炸|熵|(?<![a-z])(?:stabilit\w*|unstable|collapse\w*|diverg\w*|kl|entropy|clip\w*|reward[\s-]*hacking|nan)(?![a-z])"),
    ("logprob", "Old/Ref Logprob", "在计算 old 和 ref logprob 时，你是如何保证推理侧与训练侧一致性、并权衡重算开销的？",
     r"log[\s_-]*probs?|old\s*/\s*ref|(?<![a-z])(?:old|ref)[\s_-]*(?:policy|model|log)|参考模型|参考策略|旧策略|重要性采样|推训不一致|训练推理不一致|推理侧与训练侧|重算|概率比|(?<![a-z])(?:reference|importance|ratios?|recomput\w*)(?![a-z])"),
    ("dedup", "数据去重与防污染", "在构建训练数据时，你是如何做样本去重、清洗和防止评测集数据污染的？",
     r"近邻|相似度|阈值扫描|改写题|误删|去重|污染|泄露|重复样本|清洗|去噪|数据筛选|(?<![a-z])(?:dedup\w*|contaminat\w*|data\s*leak\w*|leakage|minhash|simhash|n-?grams?)(?![a-z])"),
    ("tool_failure", "工具执行失败处理", "当代码沙箱执行超时、工具返回异常或输出解析失败时，系统是如何容错并反馈给训练信号的？",
     r"沙箱|超时|执行失败|报错|异常|容错|解析失败|死循环|代码执行|隔离|重试|工具(?:调用|执行|失败|异常|超时|返回|报错|容错)|(?<![a-z])(?:sandbox\w*|timeouts?|tools?|oom|fallback)(?![a-z])"),
    ("alternative", "替代方案与消融", "如果只能做一次同预算消融，你会对比哪个替代方案，什么结果会改变你的判断？",
     r"消融|替代|备选|对比实验|取舍|换一种|(?<![a-z])(?:ablations?|alternatives?|baselines?|trade[\s-]*offs?|ppo|dpo|sft|rloo|reinforce)(?![a-z])"),
)
_PRIORITY = ("logprob", "dedup", "tool_failure", "sampling", "eval", "rollout", "stability", "alternative")
_TOPIC_MAP = {k: (lbl, q, re.compile(p, re.I)) for k, lbl, q, p in _TOPICS}
_ORDER = {
    "事实核实": ("eval", "sampling", "dedup", "rollout"),
    "技术深挖": ("stability", "logprob", "rollout", "tool_failure"),
    "开放讨论": ("alternative", "tool_failure", "dedup", "eval"),
}


def classify(text: str) -> str:
    if not text or not isinstance(text, str):
        return ""
    if re.search(r"有效训练组|有效组|动态补采", text):
        return "sampling"
    if re.search(r"乱码|截断|组优势", text):
        return "stability"
    if re.search(r"近邻|相似度|误删|改写题", text):
        return "dedup"
    if re.search(r"rollout|吞吐|采样提速", text, re.I) and not re.search(r"logprob|参考策略", text, re.I):
        return "rollout"
    best_key, best_hits = "", 0
    for key in _PRIORITY:
        hits = len({m.lower() for m in _TOPIC_MAP[key][2].findall(text)})
        if hits > best_hits:
            best_key, best_hits = key, hits
    return best_key


def project_excerpt(resume: str) -> str:
    """Select a recognizable Train-Lab entry in the formal résumé, never another section."""
    lines = resume.splitlines()
    for i, line in enumerate(lines):
        if not re.search(r"数学推理模型后训练|^\s*train[-_ ]?lab\b", line, re.I):
            continue
        end = i + 1
        while end < len(lines):
            part = lines[end].strip()
            if part and not part.startswith(("•", "个人项目", "·", "- ", "项目简介")):
                break
            end += 1
        block = "\n".join(lines[i:end]).strip()
        if "•" in block:
            return block
    return ""


def plan(resume: str, history: list[dict], focus: str, round_no: int, earlier: list[str]) -> dict:
    focus_key = str(focus or "").strip()
    if focus_key not in VALID_FOCUS or not _DOMAIN_RE.search(str(resume or "")):
        return {"hint": "", "switch": False, "question": ""}

    earlier_cnt = {k: 0 for k in _TOPIC_MAP}
    prev = ""
    for q in earlier or ():
        if isinstance(q, str) and q.strip():
            if prev := (classify(q) or prev):
                earlier_cnt[prev] += 1

    session_cnt = {k: 0 for k in _TOPIC_MAP}
    cur_topic, streak, uncertain, turn_uncertain = "", 0, 0, False
    for item in history or ():
        if not isinstance(item, dict):
            continue
        role, text = str(item.get("role") or "").strip().lower(), str(item.get("text") or "")
        if role == "interviewer":
            resolved = classify(text) or cur_topic
            if streak and resolved == cur_topic:
                streak += 1
            else:
                cur_topic, streak, uncertain = resolved, 1, 0
            turn_uncertain = False
            if resolved:
                session_cnt[resolved] += 1
        elif role == "candidate" and streak and not turn_uncertain and _UNCERTAIN_RE.search(text):
            turn_uncertain, uncertain = True, uncertain + 1

    order = tuple(dict.fromkeys(_ORDER[focus_key] + _PRIORITY))
    next_key = min(
        (k for k in _TOPIC_MAP if k != cur_topic),
        key=lambda k: (session_cnt[k] > 0, earlier_cnt[k] > 0, session_cnt[k], earlier_cnt[k], order.index(k)),
    )
    next_lbl, next_q, _ = _TOPIC_MAP[next_key]
    cur_lbl = _TOPIC_MAP[cur_topic][0] if cur_topic else ""
    scope = "未覆盖主题" if session_cnt[next_key] == 0 and earlier_cnt[next_key] == 0 else "待补充主题"

    if focus_key == "开放讨论" and next_key != "alternative":
        next_q = f"针对{next_lbl}，同等预算下你会怎么验证另一种方案，什么结果会让你放弃它？"
    if streak == 0:
        return {"hint": f"当前聚焦{focus_key}，建议优先切入{scope}：{next_lbl}。", "switch": False, "question": ""}
    topic_total = session_cnt[cur_topic] if cur_topic else streak
    if streak >= 3 or topic_total >= 3 or (streak >= 2 and uncertain >= 2):
        reason = "候选人多次不确定" if uncertain >= 2 else "当前主题已达追问上限"
        tag = f"（{cur_lbl}）" if cur_lbl else ""
        return {"hint": f"{reason}{tag}，请切换至{scope}：{next_lbl}（{focus_key}）。", "switch": True, "question": next_q}
    if not cur_lbl:
        return {"hint": f"尚未切入核心主题（已{streak}轮），建议结合{focus_key}转入{scope}：{next_lbl}。", "switch": False, "question": ""}
    if uncertain >= 1:
        return {"hint": f"当前主题{cur_lbl}（第{streak}轮）候选人有不确定表述，若再模糊请转入：{next_lbl}。", "switch": False, "question": ""}
    rem = max(1, 3 - max(streak, topic_total))
    return {"hint": f"当前主题{cur_lbl}（第{streak}轮），最多再追问{rem}轮，后续优先覆盖：{next_lbl}。", "switch": False, "question": ""}
