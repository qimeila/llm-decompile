"""Tenderly public trace API + 关键具体值摘要。

GET https://api.tenderly.co/api/v1/public-contract/{chain_id}/trace/{tx_hash}
（公开端点，无需 API key）
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import httpx

TENDERLY_PUBLIC_TRACE = "https://api.tenderly.co/api/v1/public-contract"

CALL_TYPES = ("CALL", "STATICCALL", "DELEGATECALL", "CALLCODE")


class TenderlyError(RuntimeError):
    pass


def fetch_trace(chain_id: int, tx_hash: str, timeout: float = 60.0) -> Dict[str, Any]:
    url = "%s/%d/trace/%s" % (TENDERLY_PUBLIC_TRACE, chain_id, tx_hash)
    last = None
    for attempt in range(1, 4):
        try:
            resp = httpx.get(url, timeout=timeout)
            if resp.status_code == 404:
                raise TenderlyError("trace not found: %s" % tx_hash)
            resp.raise_for_status()
            return resp.json()
        except TenderlyError:
            raise
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < 3:
                time.sleep(1.0 * attempt)
    raise TenderlyError("tenderly request failed: %s" % last)


def _selector(inp: Optional[str]) -> Optional[str]:
    if isinstance(inp, str) and inp.startswith("0x") and len(inp) >= 10:
        return inp[:10].lower()
    return None


def summarize(raw: Dict[str, Any], contract_address: str) -> Dict[str, Any]:
    """从 Tenderly trace 提取与本合约相关的关键具体值。"""
    contract = (contract_address or "").lower()
    ct = raw.get("call_trace") or {}

    storage: Dict[str, Dict[str, Any]] = {}
    calls: List[Dict[str, Any]] = []
    seen_calls = set()
    all_selectors: List[str] = []

    def walk(node: Dict[str, Any], depth: int) -> None:
        if depth > 12 or not isinstance(node, dict):
            return
        ctype = node.get("call_type")
        addr = (node.get("address") or "").lower()
        to = (node.get("to") or "").lower()
        frm = (node.get("from") or "").lower()

        if ctype in CALL_TYPES and (to == contract or frm == contract):
            sel = _selector(node.get("input"))
            if to == contract and sel and sel not in all_selectors:
                all_selectors.append(sel)
            key = (ctype, frm, to, sel)
            if key not in seen_calls:
                seen_calls.add(key)
                calls.append({
                    "call_type": ctype, "from": frm, "to": to,
                    "selector": sel, "value": node.get("value"),
                })

        elif ctype in ("SLOAD", "SSTORE"):
            saddr = (node.get("storage_address") or addr).lower()
            if saddr == contract:
                slots = node.get("storage_slot") or []
                orig = node.get("storage_value_original") or []
                dirty = node.get("storage_value_dirty") or []
                for i, slot in enumerate(slots):
                    slot = str(slot).lower()
                    rec = storage.setdefault(slot, {"slot": slot, "original": [], "dirty": []})
                    if i < len(orig) and orig[i] not in rec["original"]:
                        rec["original"].append(orig[i])
                    if i < len(dirty) and dirty[i] not in rec["dirty"]:
                        rec["dirty"].append(dirty[i])

        for child in (node.get("calls") or []):
            walk(child, depth + 1)

    walk(ct, 0)

    return {
        # selector：本次交易中第一次打到本合约的调用（直接调用=tx.input，内部调用=内层 call）
        "selector": all_selectors[0] if all_selectors else None,
        "selectors": all_selectors,
        "block_number": raw.get("block_number"),
        "from": (ct.get("from") or "").lower() or None,
        "to": (ct.get("to") or "").lower() or None,
        "storage": list(storage.values()),
        "calls": calls,
    }


def format_concrete_values(summary: Dict[str, Any], limit: int = 12) -> str:
    """把摘要渲染成给 LLM 的文本片段。"""
    lines: List[str] = []
    for rec in (summary.get("storage") or [])[:limit]:
        orig = ", ".join((rec.get("original") or [])[:2]) or "-"
        dirty = ", ".join((rec.get("dirty") or [])[:2]) or "-"
        lines.append("  slot %s: original=%s dirty=%s" % (rec["slot"], orig, dirty))
    for c in (summary.get("calls") or [])[:limit]:
        if c.get("to") == (summary.get("to") or ""):
            continue
        lines.append("  call %s -> %s selector=%s" % (c.get("call_type"), c.get("to"), c.get("selector")))
    return "\n".join(lines) if lines else "  (无)"
