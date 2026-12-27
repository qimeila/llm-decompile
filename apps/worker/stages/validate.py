"""Stage: validate — debug_traceCall + stateOverride 单笔历史交易差分回放（M3）。"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from packages.core.db import Database
from packages.core.replay import build_call, compare, trace_call
from packages.core.rpc import AlchemyClient
from packages.core.solc import compile_source

log = logging.getLogger("llm-decompile.worker.validate")

STAGE = "validate"
MAX_VALIDATE_TXS = 3


def pick_traces(traces: List[Dict[str, Any]], limit: int = MAX_VALIDATE_TXS) -> List[Dict[str, Any]]:
    """尽量挑不同 selector 的交易。"""
    picked: List[Dict[str, Any]] = []
    seen = set()
    for tr in traces:
        sel = (tr.get("selector") or "").lower()
        if sel and sel in seen:
            continue
        if sel:
            seen.add(sel)
        picked.append(tr)
        if len(picked) >= limit:
            break
    return picked


def run_validate(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 90)
    db.add_event(task_id, STAGE, "info", "validating via debug_traceCall + stateOverride")

    result = db.get_result(task_id)
    if not result or not result.get("source"):
        raise RuntimeError("no decompiled source to validate")
    if task.get("chain_id") != 1:
        db.add_event(task_id, STAGE, "warn", "validation currently only supports chain 1")
        return {"skipped": True}
    if not settings.solid_rpc_url:
        db.add_event(task_id, STAGE, "warn", "SOLID_RPC_URL not configured, skip validation")
        return {"skipped": True}

    compiled = compile_source(result["source"])
    if not compiled.get("ok"):
        raise RuntimeError("decompiled source no longer compiles")
    deployed = compiled.get("deployed_bytecode") or ""
    if not deployed:
        raise RuntimeError("solc returned no deployedBytecode")

    traces = db.get_traces(task_id)
    targets = pick_traces(traces)
    if not targets:
        db.add_event(task_id, STAGE, "warn", "no traces to validate")
        return {"passed": 0, "total": 0}

    alchemy = AlchemyClient(settings)
    contract = task["address"].lower()
    override = {contract: {"code": "0x" + deployed}}
    db.clear_validation_runs(task_id)

    runs: List[Dict[str, Any]] = []
    for tr in targets:
        tx_hash = tr["tx_hash"]
        block_number = tr.get("block_number")
        try:
            tx = alchemy.call(task["chain_id"], "eth_getTransactionByHash", [tx_hash])
            if not tx:
                raise RuntimeError("tx not found: %s" % tx_hash)
            call = build_call(tx)
            if block_number is None:
                block_number = int(tx.get("blockNumber") or "0x0", 16)
            block = hex(max(0, int(block_number) - 1))

            b_call = trace_call(settings.solid_rpc_url, call, block, "callTracer",
                                {"withLog": True})
            c_call = trace_call(settings.solid_rpc_url, call, block, "callTracer",
                                {"withLog": True}, override)
            b_pre = trace_call(settings.solid_rpc_url, call, block, "prestateTracer",
                               {"diffMode": True})
            c_pre = trace_call(settings.solid_rpc_url, call, block, "prestateTracer",
                               {"diffMode": True}, override)

            cmp = compare(b_call, c_call, b_pre, c_pre, contract)
            passed = bool(cmp["passed"])
            db.add_validation_run(task_id, tx_hash, int(block_number or 0), passed, cmp["diff"])
            runs.append({"tx_hash": tx_hash, "passed": passed,
                         "error_match": cmp["error_match"],
                         "output_match": cmp["output_match"],
                         "storage_match": cmp["storage_match"],
                         "logs_match": cmp["logs_match"]})
            db.add_event(task_id, STAGE, "info",
                         "validate %s -> %s" % (tx_hash[:12], "PASS" if passed else "FAIL"),
                         cmp["diff"])
        except Exception as exc:  # noqa: BLE001
            db.add_validation_run(task_id, tx_hash, int(block_number or 0), False,
                                  {"error": str(exc)[:500]})
            db.add_event(task_id, STAGE, "error", "validate %s failed: %s" % (tx_hash, exc))

    passed_n = sum(1 for r in runs if r["passed"])
    total = len(targets)
    confidence = round(passed_n / total, 3) if total else None
    validation = {"passed": passed_n, "total": total, "confidence": confidence, "runs": runs}
    db.update_result_validation(task_id, validation, confidence)
    db.update_stage(task_id, STAGE, 100)
    db.add_event(task_id, STAGE, "info",
                 "validate: %d/%d passed (confidence=%s)" % (passed_n, total, confidence),
                 validation)
    log.info("task %s: validate %d/%d passed", task_id, passed_n, total)
    return {"passed": passed_n, "total": total, "confidence": confidence}
