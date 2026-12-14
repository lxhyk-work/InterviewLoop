"""本地假模型服务（OpenAI 兼容），仅用于离线验证界面与链路，不参与实际使用。

运行： .venv\\Scripts\\python.exe tests\\fake_llm.py --port 8801
"""
from __future__ import annotations

import argparse
import json
import re
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

QUESTIONS = [
    {"category": "自我介绍", "question": "先用两分钟介绍一下你自己，重点讲和这个岗位相关的经历。", "focus": "表达结构与岗位匹配度"},
    {"category": "项目深挖", "question": "推荐系统里排序服务是你负责的，具体怎么做的两级缓存？", "focus": "缓存设计与一致性"},
    {"category": "项目深挖", "question": "QPS 从 750 提到 1650，瓶颈是怎么定位的？", "focus": "性能分析路径"},
    {"category": "技术基础", "question": "Redis 缓存和本地缓存分别适合什么场景？", "focus": "技术选型"},
    {"category": "行为题", "question": "讲一次你和同事在方案上意见不一致的经历，最后怎么解决的？", "focus": "协作与推动"},
    {"category": "反问", "question": "你有什么想问我们的？", "focus": "对岗位的理解"},
]

ANSWER = (
    "我负责推荐系统的排序服务，核心是用 Redis 做两级缓存、批量召回和热点隔离，"
    "把 QPS 从 750 提到 1650，P99 从 185ms 降到 48ms。"
    "具体做法是本地缓存扛热点、Redis 共享缓存兜底，再加批量聚合减少网络往返。"
    "【待补充：缓存过期策略和击穿保护的具体参数】"
)

EVALUATION = {
    "score": 82,
    "verdict": "结构清楚，量化结果有说服力，但一致性细节不够。",
    "strengths": ["先给结论再展开，节奏好", "有 QPS 和延迟的量化结果"],
    "improvements": ["补充缓存与数据库的一致性方案", "说明热点 key 的具体处理"],
    "better_answer": "我负责排序服务，用本地缓存加 Redis 两级缓存，配合批量召回和热点隔离，把 QPS 从 750 提到 1650，P99 从 185ms 降到 48ms；一致性上采用先更新数据库再删缓存，并对热点 key 做逻辑过期。",
}


DUEL_QUESTIONS = [
    "简历里写你负责推荐系统排序服务，具体负责哪一部分？",
    "QPS 从 750 提升到 1650，这个数字是怎么统计出来的？",
    "两级缓存的一致性你们怎么保证？",
    "如果缓存集群整体故障，降级策略是什么？",
    "这个项目里你个人最大的贡献是什么？",
]

DUEL_ANSWER = (
    "我负责排序服务的缓存和召回链路。具体是本地缓存加 Redis 两级缓存、批量召回聚合，"
    "材料里记录 QPS 从 750 提升到 1650、P99 从 185ms 降到 48ms。"
    "热点 key 用逻辑过期，后台异步重建。"
)

DUEL_REPORT = """# 双人模拟复盘

## 面试官覆盖
- 追问了个人贡献、指标口径、缓存一致性、故障降级。

## 候选人回答
- 回答与项目材料基本一致，引用了 QPS 和 P99 数据。
- 一致性细节还可以补充“先更新库再删缓存”。

## 需要补强
1. 指标口径：说明 QPS 的统计窗口。
2. 故障降级：补充本地缓存兜底和限流。

## 下一轮建议
把缓存一致性练成 30 秒口述。
"""

FOLLOWUPS = [
    {
        "question": "你说的两级缓存里，热点 key 的过期时间和击穿保护是怎么定的？",
        "focus": "缓存一致性与边界处理",
    },
    {
        "question": "如果 Redis 整个集群挂了，你的降级策略是什么？",
        "focus": "故障降级与可用性",
    },
    {
        "question": "这几层缓存同时存在时，怎么保证和数据库的数据一致性？",
        "focus": "一致性方案",
    },
]

REPORT = """# 模拟面试总结

## 总体评分
82 / 100

## 亮点
- 项目指标表达清晰，有量化结果。
- 回答结构完整，能先给结论。

## 主要短板
1. 缓存一致性方案讲得不够细。
2. 行为题缺少冲突解决的具体动作。

## 逐题点评
- 自我介绍：信息密度不错。
- 排序服务缓存：技术细节可再深入。

## 下一步
把「先更新库再删缓存 + 逻辑过期」练成一段 30 秒的口述。
"""


def _decide(messages: list[dict]) -> str:
    text = "\n".join(str(m.get("content", "")) for m in messages)
    if "你是面试教练，正在复盘" in text:
        return DUEL_REPORT
    if "你是面试官，正在面试一位候选人" in text:
        match = re.search(r"现在是第\s*(\d+)\s*轮", text)
        index = (int(match.group(1)) - 1) if match else 0
        return DUEL_QUESTIONS[index % len(DUEL_QUESTIONS)]
    if "你是候选人，正在参加" in text:
        return DUEL_ANSWER
    if "本链的第" in text:
        match = re.search(r"本链的第\s*(\d+)\s*个追问", text)
        index = (int(match.group(1)) - 1) if match else 0
        return json.dumps(FOLLOWUPS[index % len(FOLLOWUPS)], ensure_ascii=False)
    if "只输出 JSON 数组" in text or "JSON 数组" in text:
        return json.dumps(QUESTIONS, ensure_ascii=False)
    if "只输出 JSON" in text:
        return json.dumps(EVALUATION, ensure_ascii=False)
    if "Markdown 总结报告" in text:
        return REPORT
    return ANSWER


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    content = _decide(body.get("messages") or [])
    model = body.get("model") or "fake-flash"
    if body.get("stream"):
        def gen():
            for i in range(0, len(content), 12):
                piece = content[i : i + 12]
                payload = {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                time.sleep(0.02)
            done = {
                "id": "chatcmpl-fake",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield "data: " + json.dumps(done, ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    return JSONResponse(
        {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200},
        }
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8801)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
