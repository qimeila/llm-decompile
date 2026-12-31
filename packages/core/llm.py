"""LLM API gateway 客户端（OpenAI 兼容 /v1/chat/completions）。"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import httpx


class LlmError(RuntimeError):
    pass


class LlmGateway:
    def __init__(self, settings: Any, timeout: float | None = None,
                 retries: int | None = None):
        self.base = (getattr(settings, "llm_url", "") or "").rstrip("/")
        self.api_key = getattr(settings, "llm_api_key", "") or ""
        self.model = getattr(settings, "llm_model", "") or ""
        self.efficiency = getattr(settings, "llm_efficiency", "") or ""
        configured_timeout = getattr(settings, "llm_timeout", None)
        configured_retries = getattr(settings, "llm_retries", None)
        self.timeout = float(timeout if timeout is not None
                             else configured_timeout if configured_timeout is not None
                             else 300.0)
        self.retries = int(retries if retries is not None
                           else configured_retries if configured_retries is not None
                           else 3)

    def chat(self, messages: List[Dict[str, str]], max_tokens: Optional[int] = None,
             temperature: float = 0.2) -> Dict[str, Any]:
        if not self.base:
            raise LlmError("LLM gateway not configured (llmgateway.ini / LLM_GATEWAY_URL)")
        url = self.base + "/v1/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        # 默认不传 max_tokens：让模型用满上下文窗口（1M），不人为截断
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if self.efficiency:
            payload["efficiency"] = self.efficiency
        headers = {"Authorization": "Bearer " + self.api_key,
                   "Content-Type": "application/json"}

        last: Any = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = httpx.post(url, json=payload, headers=headers, timeout=self.timeout)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt < self.retries:
                    time.sleep(1.0 * attempt)
        raise LlmError("LLM gateway failed after %d attempts: %s" % (self.retries, last))


def extract_code(text: str) -> str:
    """从 LLM 回复里提取 ```solidity ... ``` 代码块。"""
    import re
    if not text:
        return ""
    m = re.search(r"```(?:solidity|sol)?\s*\n(.*?)```", text, flags=re.S | re.I)
    if m:
        return m.group(1).strip()
    return text.strip()
