"""Stage: trace — Etherscan 找历史交易 → Tenderly public trace → 关键具体值摘要。"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from packages.core.db import Database
from packages.core.etherscan import fetch_txlist
from packages.core.tenderly import fetch_trace, summarize

log = logging.getLogger("llm-decompile.worker.trace")

STAGE = "trace"
MAX_TRACES = 8
TX_FETCH_LIMIT = 100
PER_SELECTOR = 2


def pick_txs(txs: List[Dict[str, Any]], address: str, limit: int = MAX_TRACES) -> List[Dict[str, Any]]:
    """只挑成功交易（to == 合约），按 selector 尽量覆盖不同函数。"""
    addr = (address or "").lower()
    by_selector: Dict[str, List[Dict[str, Any]]] = {}
    for t in txs:
        if str(t.get("isError", "0")) != "0":
            continue
        if str(t.get("txreceipt_status", "1")) != "1":
            continue
        if (t.get("to") or "").lower() != addr:
            continue
        sel = (t.get("methodId") or (t.get("input") or "")[:10] or "").lower() or "0x"
        bucket = by_selector.setdefault(sel, [])
        if len(bucket) < PER_SELECTOR:
            bucket.append(t)

    picked: List[Dict[str, Any]] = []
    seen = set()
    for round_idx in range(PER_SELECTOR):
        for _sel, bucket in by_selector.items():
            if round_idx < len(bucket):
                tx = bucket[round_idx]
                h = tx.get("hash")
                if h and h not in seen:
                    seen.add(h)
                    picked.append(tx)
                    if len(picked) >= limit:
                        return picked
    return picked


def run_trace(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 10)
    db.add_event(task_id, STAGE, "info", "fetching historical transactions from Etherscan")

    txs = fetch_txlist(settings.etherscan_api_key, task["chain_id"], task["address"],
                       offset=TX_FETCH_LIMIT)
    picked = pick_txs(txs, task["address"], MAX_TRACES)

    rows: List[Dict[str, Any]] = []
    for tx in picked:
        tx_hash = tx.get("hash")
        if not tx_hash:
            continue
        try:
            raw = fetch_trace(task["chain_id"], tx_hash)
            summary = summarize(raw, task["address"])
        except Exception as exc:  # noqa: BLE001
            db.add_event(task_id, STAGE, "warn", "trace failed %s: %s" % (tx_hash, exc))
            continue
        block_number = None
        if tx.get("blockNumber"):
            try:
                block_number = int(tx["blockNumber"])
            except ValueError:
                block_number = None
        rows.append({
            "tx_hash": tx_hash,
            "block_number": block_number,
            "selector": summary.get("selector") or (tx.get("methodId") or "").lower() or None,
            "summary": summary,
        })

    db.replace_traces(task_id, rows)
    db.update_stage(task_id, STAGE, 20)
    db.add_event(task_id, STAGE, "info",
                 "trace: %d txs picked, %d traces saved" % (len(picked), len(rows)),
                 {"picked": len(picked), "saved": len(rows)})
    log.info("task %s: trace %d txs -> %d summaries", task_id, len(picked), len(rows))
    return {"picked": len(picked), "saved": len(rows)}
