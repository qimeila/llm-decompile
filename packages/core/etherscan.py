"""Etherscan v2 API: 合约历史交易列表。"""
from __future__ import annotations

from typing import Any, Dict, List

import httpx

ETHERSCAN_V2 = "https://api.etherscan.io/v2/api"


class EtherscanError(RuntimeError):
    pass


def fetch_txlist(api_key: str, chain_id: int, address: str, offset: int = 100) -> List[Dict[str, Any]]:
    """按时间倒序返回与该合约相关的交易（to/from 命中）。"""
    if not api_key:
        raise EtherscanError("ETHERSCAN_API_KEY not configured")
    params = {
        "chainid": chain_id,
        "module": "account",
        "action": "txlist",
        "address": address,
        "startblock": 0,
        "endblock": 99999999,
        "page": 1,
        "offset": offset,
        "sort": "desc",
        "apikey": api_key,
    }
    resp = httpx.get(ETHERSCAN_V2, params=params, timeout=25)
    resp.raise_for_status()
    body = resp.json()

    if str(body.get("status")) == "1":
        return body.get("result") or []

    result = body.get("result")
    if isinstance(result, list):
        return result
    text = "%s %s" % (body.get("message", ""), result)
    if "No transactions found" in text:
        return []
    raise EtherscanError("etherscan: %s" % text[:300])
