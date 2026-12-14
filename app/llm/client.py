"""OpenAI 兼容的模型客户端（DeepSeek 官方 / 中转站均可）。"""
from __future__ import annotations

import logging
import threading
import time
from typing import Iterator
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg or {}
        self._client = None
        self._sig = None
        self._usage_lock = threading.Lock()
        self._usage = {"reported_requests": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def usage(self) -> dict:
        """Only count provider-reported totals. Interrupted requests may have no usage."""
        with self._usage_lock:
            return dict(self._usage)

    def _record_usage(self, usage) -> None:
        incoming = getattr(usage, "prompt_tokens", None)
        outgoing = getattr(usage, "completion_tokens", None)
        if not isinstance(incoming, int) or not isinstance(outgoing, int):
            return
        with self._usage_lock:
            self._usage["reported_requests"] += 1
            self._usage["prompt_tokens"] += incoming
            self._usage["completion_tokens"] += outgoing
        log.info("模型回报用量 input=%d output=%d", incoming, outgoing)

    def _ensure(self):
        api = self.cfg.get("api", {})
        base_url = (api.get("base_url") or "").rstrip("/")
        api_key = api.get("api_key") or ""
        timeout = float(api.get("timeout") or 60)
        if not base_url:
            raise LLMError("请先在设置里填写 API Base URL")
        if not api_key:
            raise LLMError("请先在设置里填写 API Key")
        sig = (base_url, api_key, timeout)
        if self._client is None or sig != self._sig:
            try:
                from openai import OpenAI
            except Exception as exc:  # pragma: no cover
                raise LLMError("openai SDK 未安装，请运行 start.bat") from exc
            self._client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=1)
            self._sig = sig
        return self._client

    def _request(self, messages, stream: bool, max_tokens=None, temperature=None):
        client = self._ensure()
        api = self.cfg.get("api", {})
        kwargs = dict(
            model=api.get("model") or "deepseek-chat",
            messages=messages,
            stream=stream,
            max_tokens=int(max_tokens or api.get("max_tokens") or 420),
            temperature=float(api.get("temperature", 0.6) if temperature is None else temperature),
        )
        if stream and urlsplit(api.get("base_url") or "").hostname == "api.deepseek.com":
            kwargs["stream_options"] = {"include_usage": True}
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise LLMError(_friendly(exc)) from exc

    def stream(
        self,
        messages: list[dict],
        max_tokens: int | None = None,
        temperature: float | None = None,
        cancel: threading.Event | None = None,
    ) -> Iterator[str]:
        last_error: LLMError | None = None
        for attempt in range(2):
            if cancel is not None and cancel.is_set():
                return
            try:
                resp = self._request(messages, True, max_tokens, temperature)
            except LLMError as exc:
                last_error = exc
                if attempt == 0 and _retryable(str(exc)) and not _cancelled(cancel):
                    time.sleep(0.8)
                    continue
                raise

            produced = counted = False
            try:
                for chunk in resp:
                    if not counted and getattr(chunk, "usage", None) is not None:
                        self._record_usage(chunk.usage)
                        counted = True
                    if cancel is not None and cancel.is_set():
                        break
                    try:
                        delta = chunk.choices[0].delta.content
                    except Exception:
                        delta = None
                    if delta:
                        produced = True
                        yield delta
                return
            except Exception as exc:
                message = _friendly(exc)
                last_error = LLMError(message)
                if attempt == 0 and not produced and _retryable(message) and not _cancelled(cancel):
                    time.sleep(0.8)
                    continue
                raise LLMError(message) from exc
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
        if last_error:
            raise last_error

    def complete(self, messages: list[dict], max_tokens: int | None = None, temperature: float | None = None) -> str:
        return "".join(self.stream(messages, max_tokens, temperature))

    def test(self, cfg: dict | None = None) -> str:
        saved = self.cfg
        if cfg:
            self.cfg = cfg
        try:
            self._client = None
            reply = self.complete(
                [
                    {"role": "system", "content": "只回复两个字：可用"},
                    {"role": "user", "content": "连通性测试"},
                ],
                max_tokens=16,
                temperature=0,
            )
            return reply.strip() or "可用"
        finally:
            self.cfg = saved


def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _retryable(message: str) -> bool:
    return any(key in message for key in ("超时", "连不上", "timed out", "timeout", "connect"))


def _friendly(exc: Exception) -> str:
    name = type(exc).__name__
    text = str(exc)
    low = text.lower()
    if "401" in low or "authentication" in low or "invalid api key" in low or name == "AuthenticationError":
        return "API Key 无效或已过期（401），请在设置里核对"
    if "404" in low or name == "NotFoundError":
        return "模型名或 Base URL 不对（404），请核对 model 与 base_url"
    if "429" in low or name == "RateLimitError":
        return "请求太频繁或额度不足（429）"
    if "timeout" in low or name == "APITimeoutError":
        return "请求超时，检查网络或把超时时间调大"
    if "connect" in low or name == "APIConnectionError":
        return "连不上 API，检查网络、代理或 base_url"
    if name == "LLMError":
        return text
    return f"{name}: {text[:180]}"
