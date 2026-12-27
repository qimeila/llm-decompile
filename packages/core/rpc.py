"""Minimal Alchemy JSON-RPC client (sync)."""
from __future__ import annotations

import time
from typing import Any, List

import httpx


class RpcError(RuntimeError):
    pass


class AlchemyClient:
    def __init__(self, settings: Any, timeout: float = 20.0, retries: int = 3):
        self.settings = settings
        self.timeout = timeout
        self.retries = retries

    def call(self, chain_id: int, method: str, params: List[Any]) -> Any:
        url = self.settings.alchemy_rpc_url(chain_id)
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last: Any = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = httpx.post(url, json=payload, timeout=self.timeout)
                resp.raise_for_status()
                body = resp.json()
                if "error" in body and body["error"] is not None:
                    raise RpcError("%s: %s" % (method, body["error"]))
                return body.get("result")
            except Exception as exc:  # httpx 错误 / JSON 错误 / RpcError
                last = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (2 ** (attempt - 1)))
        raise RpcError("%s failed after %d attempts: %s" % (method, self.retries, last))

    def get_code(self, chain_id: int, address: str, block: str = "latest") -> str:
        result = self.call(chain_id, "eth_getCode", [address, block])
        if not isinstance(result, str):
            raise RpcError("eth_getCode returned non-string result")
        return result
