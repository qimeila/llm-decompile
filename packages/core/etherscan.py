"""Etherscan v2 API: 合约相关交易（直接 + 内部调用）。"""
from __future__ import annotations

import time
from typing import Any, Dict, List

import httpx

ETHERSCAN_V2 = "https://api.etherscan.io/v2/api"


class EtherscanError(RuntimeError):
    pass


def _fetch(api_key: str, chain_id: int, action: str, address: str,
           offset: int = 100) -> List[Dict[str, Any]]:
    if not api_key:
        raise EtherscanError("ETHERSCAN_API_KEY not configured")
    params = {
        "chainid": chain_id,
        "module": "account",
        "action": action,
        "address": address,
        "startblock": 0,
        "endblock": 99999999,
        "page": 1,
        "offset": offset,
        "sort": "desc",
        "apikey": api_key,
    }
    last: Any = None
    body: Dict[str, Any] = {}
    for attempt in range(1, 4):
        try:
            resp = httpx.get(ETHERSCAN_V2, params=params, timeout=25)
            resp.raise_for_status()
            body = resp.json()
            break
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < 3:
                time.sleep(1.0 * attempt)
    if not body:
        raise EtherscanError("etherscan %s request failed: %s" % (action, last))

    if str(body.get("status")) == "1":
        return body.get("result") or []
    result = body.get("result")
    if isinstance(result, list):
        return result
    text = "%s %s" % (body.get("message", ""), result)
    if "No transactions found" in text or "No records found" in text:
        return []
    raise EtherscanError("etherscan %s: %s" % (action, text[:300]))


def fetch_txlist(api_key: str, chain_id: int, address: str, offset: int = 100) -> List[Dict[str, Any]]:
    """直接交易（txlist）。"""
    return _fetch(api_key, chain_id, "txlist", address, offset)


def fetch_internal_txlist(api_key: str, chain_id: int, address: str,
                          offset: int = 100) -> List[Dict[str, Any]]:
    """内部调用交易（txlistinternal）：hash 是父交易 hash。"""
    return _fetch(api_key, chain_id, "txlistinternal", address, offset)
