"""LLM API gateway 客户端（OpenAI 兼容 /v1/chat/completions）。"""
from __future__ import annotations

import time
from typing import Any, Dict, List

import httpx


class LlmError(RuntimeError):
    pass


class LlmGateway:
    def __init__(self, settings: Any, timeout: float = 180.0, retries: int = 3):
        self.base = (getattr(settings, "llm_url", "") or "").rstrip("/")
        self.api_key = getattr(settings, "llm_api_key", "") or ""
        self.model = getattr(settings, "llm_model", "") or ""
        self.efficiency = getattr(settings, "llm_efficiency", "") or ""
        self.timeout = timeout
        self.retries = retries

    def chat(self, messages: List[Dict[str, str]], max_tokens: int = 4096,
             temperature: float = 0.2) -> Dict[str, Any]:
        if not self.base:
            raise LlmError("LLM gateway not configured (llmgateway.ini / LLM_GATEWAY_URL)")
        url = self.base + "/v1/chat/completions"
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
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
