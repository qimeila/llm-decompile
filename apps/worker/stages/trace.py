"""Stage: trace — Etherscan 直接交易 + 内部调用交易 → Tenderly trace → 关键具体值摘要。

- 直接交易：txlist（to == 合约）
- 内部调用交易：txlistinternal（父交易 hash，内部 call 的 to == 合约）
- Tenderly public trace 里从「call to 合约」的 input 取 selector（支持内部调用）
- 尽量覆盖多个 selector：每个 selector 最多 PER_SELECTOR 笔，总数上限 MAX_TRACES
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from packages.core.db import Database
from packages.core.etherscan import fetch_internal_txlist, fetch_txlist
from packages.core.tenderly import fetch_trace, summarize

log = logging.getLogger("llm-decompile.worker.trace")

STAGE = "trace"
TX_FETCH_LIMIT = 200
MAX_TRACES = 24
PER_SELECTOR = 2
MAX_INTERNAL_PROBE = 30


def direct_candidates(txs: List[Dict[str, Any]],
                      address: str) -> Dict[str, List[Dict[str, Any]]]:
    """直接调用（to == 合约、成功）按 selector 分组。"""
    addr = (address or "").lower()
    by_sel: Dict[str, List[Dict[str, Any]]] = {}
    for t in txs:
        if str(t.get("isError", "0")) != "0":
            continue
        if str(t.get("txreceipt_status", "1")) != "1":
            continue
        if (t.get("to") or "").lower() != addr:
            continue
        sel = ((t.get("methodId") or "") or (t.get("input") or "")[:10] or "0x").lower()
        by_sel.setdefault(sel, []).append(t)
    return by_sel


def internal_candidates(txs: List[Dict[str, Any]],
                        address: str) -> List[Dict[str, Any]]:
    """内部调用（txlistinternal，to == 合约、成功）→ 去重后的父交易列表。"""
    addr = (address or "").lower()
    out: List[Dict[str, Any]] = []
    seen = set()
    for t in txs:
        if str(t.get("isError", "0")) != "0":
            continue
        if (t.get("to") or "").lower() != addr:
            continue
        h = t.get("hash")
        if not h or h in seen:
            continue
        seen.add(h)
        out.append(t)
    return out


def run_trace(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 10)
    db.add_event(task_id, STAGE, "info", "fetching direct + internal transactions from Etherscan")

    direct = fetch_txlist(settings.etherscan_api_key, task["chain_id"], task["address"],
                          offset=TX_FETCH_LIMIT)
    internal = fetch_internal_txlist(settings.etherscan_api_key, task["chain_id"],
                                     task["address"], offset=TX_FETCH_LIMIT)

    direct_by_sel = direct_candidates(direct, task["address"])
    internals = internal_candidates(internal, task["address"])

    rows: List[Dict[str, Any]] = []
    used = set()
    sel_counts: Dict[str, int] = {}

    def add_row(tx_hash: str, block_number: Any, summary: Dict[str, Any],
                fallback_selector: Any = None) -> None:
        sel = (summary.get("selector") or fallback_selector or "0x").lower()
        rows.append({"tx_hash": tx_hash, "block_number": block_number,
                     "selector": sel, "summary": summary})
        used.add(tx_hash)
        for s in (summary.get("selectors") or [sel]):
            sel_counts[s] = sel_counts.get(s, 0) + 1

    # 1) 直接交易：每个 selector 取前 PER_SELECTOR 笔
    for sel, lst in direct_by_sel.items():
        if len(rows) >= MAX_TRACES:
            break
        for t in lst[:PER_SELECTOR]:
            if len(rows) >= MAX_TRACES:
                break
            h = t.get("hash")
            if not h or h in used:
                continue
            try:
                raw = fetch_trace(task["chain_id"], h)
                summary = summarize(raw, task["address"])
            except Exception as exc:  # noqa: BLE001
                db.add_event(task_id, STAGE, "warn", "trace failed %s: %s" % (h, exc))
                continue
            bn = int(t.get("blockNumber") or 0) or None
            add_row(h, bn, summary, fallback_selector=sel)

    # 2) 内部调用交易：逐个 probe，保留能补足 selector 覆盖的
    probes = 0
    for t in internals:
        if len(rows) >= MAX_TRACES or probes >= MAX_INTERNAL_PROBE:
            break
        h = t.get("hash")
        if not h or h in used:
            continue
        probes += 1
        try:
            raw = fetch_trace(task["chain_id"], h)
            summary = summarize(raw, task["address"])
        except Exception as exc:  # noqa: BLE001
            db.add_event(task_id, STAGE, "warn", "internal trace failed %s: %s" % (h, exc))
            continue
        sels = summary.get("selectors") or []
        if not sels:
            continue
        if all(sel_counts.get(s, 0) >= PER_SELECTOR for s in sels):
            continue
        bn = int(t.get("blockNumber") or 0) or None
        add_row(h, bn, summary)

    db.replace_traces(task_id, rows)
    db.set_checkpoint(task_id, STAGE, 20)
    db.update_stage(task_id, STAGE, 20)
    db.add_event(task_id, STAGE, "info",
                 "trace: direct_sel=%d internal_parents=%d -> %d traces, %d selectors" % (
                     len(direct_by_sel), len(internals), len(rows), len(sel_counts)),
                 {"traces": len(rows), "selectors": sorted(sel_counts)})
    log.info("task %s: trace %d rows (%d selectors)", task_id, len(rows), len(sel_counts))
    return {"traces": len(rows), "selectors": len(sel_counts)}
