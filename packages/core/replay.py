"""M3: debug_traceCall + stateOverride 单笔历史交易差分回放。"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import httpx


class ReplayError(RuntimeError):
    pass


def rpc_call(url: str, method: str, params: List[Any], timeout: float = 90.0,
             retries: int = 3) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    last: Any = None
    for attempt in range(1, retries + 1):
        try:
            resp = httpx.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            body = resp.json()
            if body.get("error"):
                raise ReplayError("%s: %s" % (method, body["error"]))
            return body.get("result")
        except ReplayError:
            raise
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(1.0 * attempt)
    raise ReplayError("%s failed: %s" % (method, last))


def build_call(tx: Dict[str, Any]) -> Dict[str, Any]:
    """eth_getTransactionByHash 的结果 → debug_traceCall 的 call 对象。"""
    call: Dict[str, Any] = {
        "from": tx.get("from"),
        "to": tx.get("to"),
        "gas": tx.get("gas"),
        "value": tx.get("value"),
        "data": tx.get("input"),
    }
    if tx.get("maxFeePerGas"):
        # EIP-1559：不能同时给 gasPrice 和 maxFeePerGas
        call["maxFeePerGas"] = tx["maxFeePerGas"]
        if tx.get("maxPriorityFeePerGas"):
            call["maxPriorityFeePerGas"] = tx["maxPriorityFeePerGas"]
    elif tx.get("gasPrice"):
        call["gasPrice"] = tx["gasPrice"]
    for key in ("nonce", "accessList", "type"):
        if tx.get(key):
            call[key] = tx[key]
    return call


def trace_call(url: str, call: Dict[str, Any], block: str, tracer: str,
               tracer_config: Optional[Dict[str, Any]] = None,
               state_override: Optional[Dict[str, Any]] = None,
               block_overrides: Optional[Dict[str, Any]] = None) -> Any:
    cfg: Dict[str, Any] = {"tracer": tracer}
    if tracer_config:
        cfg["tracerConfig"] = tracer_config
    if block_overrides:
        cfg["blockOverrides"] = block_overrides
    if state_override:
        cfg["stateOverrides"] = state_override
    return rpc_call(url, "debug_traceCall", [call, block, cfg])


def _logs_key(logs: Optional[List[Dict[str, Any]]]):
    out = []
    for log in logs or []:
        out.append((
            (log.get("address") or "").lower(),
            tuple(t.lower() for t in (log.get("topics") or [])),
            (log.get("data") or "").lower(),
        ))
    return out


def storage_diff(prestate: Optional[Dict[str, Any]], address: str) -> Dict[str, str]:
    """从 prestateTracer(diffMode) 的 post 里取该地址的 storage diff。"""
    post = (prestate or {}).get("post") or {}
    rec = post.get(address) or post.get(address.lower()) or {}
    storage = rec.get("storage") or {}
    return {k.lower(): (v or "").lower() for k, v in storage.items()}


def compare(baseline_call: Optional[Dict[str, Any]], candidate_call: Optional[Dict[str, Any]],
            baseline_pre: Optional[Dict[str, Any]], candidate_pre: Optional[Dict[str, Any]],
            contract: str) -> Dict[str, Any]:
    b = baseline_call or {}
    c = candidate_call or {}

    error_match = (b.get("error") == c.get("error")
                   and b.get("revertReason") == c.get("revertReason"))
    output_match = (b.get("output") or "").lower() == (c.get("output") or "").lower()
    storage_match = storage_diff(baseline_pre, contract) == storage_diff(candidate_pre, contract)
    logs_match = _logs_key(b.get("logs")) == _logs_key(c.get("logs"))

    passed = bool(error_match and output_match and storage_match and logs_match)
    return {
        "passed": passed,
        "error_match": error_match,
        "output_match": output_match,
        "storage_match": storage_match,
        "logs_match": logs_match,
        "diff": {
            "baseline_error": b.get("error") or b.get("revertReason"),
            "candidate_error": c.get("error") or c.get("revertReason"),
            "baseline_output": b.get("output"),
            "candidate_output": c.get("output"),
            "baseline_logs": len(b.get("logs") or []),
            "candidate_logs": len(c.get("logs") or []),
            "logs_equal": logs_match,
            "baseline_log_topics": [l.get("topics") for l in (b.get("logs") or [])][:5],
            "candidate_log_topics": [l.get("topics") for l in (c.get("logs") or [])][:5],
            "baseline_storage": storage_diff(baseline_pre, contract),
            "candidate_storage": storage_diff(candidate_pre, contract),
        },
    }


def trace_tx(url: str, tx_hash: str, tracer: str,
             tracer_config: Optional[Dict[str, Any]] = None) -> Any:
    """debug_traceTransaction：实际链上执行结果（baseline）。"""
    cfg: Dict[str, Any] = {"tracer": tracer}
    if tracer_config:
        cfg["tracerConfig"] = tracer_config
    return rpc_call(url, "debug_traceTransaction", [tx_hash, cfg])


def adjust_fee(call: Dict[str, Any], base_fee_hex: Optional[str]) -> Dict[str, Any]:
    """把 gasPrice/maxFeePerGas 提到 >= block base fee*2，避免 traceCall 报
    `max fee per gas less than block base fee`（block-1 的 base fee 可能高于 tx 的 maxFee）。"""
    if not base_fee_hex:
        return call
    try:
        base = int(base_fee_hex, 16)
    except (TypeError, ValueError):
        return call
    need = base * 2
    if call.get("maxFeePerGas"):
        try:
            if int(call["maxFeePerGas"], 16) < need:
                call["maxFeePerGas"] = hex(need)
        except ValueError:
            pass
        if call.get("maxPriorityFeePerGas"):
            try:
                if int(call["maxPriorityFeePerGas"], 16) > int(call["maxFeePerGas"], 16):
                    call["maxPriorityFeePerGas"] = call["maxFeePerGas"]
            except ValueError:
                pass
    elif call.get("gasPrice"):
        try:
            if int(call["gasPrice"], 16) < need:
                call["gasPrice"] = hex(need)
        except ValueError:
            pass
    return call
