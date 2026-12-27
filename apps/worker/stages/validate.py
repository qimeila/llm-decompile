"""Stage: validate — debug_traceCall + stateOverride 差分回放（M3）。

- 基线：实际链上执行（debug_traceTransaction）
- 候选：同一笔 tx 在 block-1 上做 debug_traceCall + stateOverride(code=反编译合约)
- 对比：error/revert、返回值、storage diff
- 不一致 → 把 diff 回传给 LLM 修对应函数 → 重新聚合编译 → 再验证（最多 MAX_VALIDATE_ROUNDS 轮）
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Tuple

from apps.worker.stages.aggregate import run_aggregate
from packages.core.db import Database
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT
from packages.core.replay import build_call, compare, trace_call, trace_tx
from packages.core.rpc import AlchemyClient
from packages.core.solc import compile_source

log = logging.getLogger("llm-decompile.worker.validate")

STAGE = "validate"
MAX_VALIDATE_TXS = 20
MAX_VALIDATE_ROUNDS = 3


def pick_traces(traces: List[Dict[str, Any]],
                limit: int = MAX_VALIDATE_TXS) -> List[Dict[str, Any]]:
    """每个 selector 取一笔（优先覆盖不同函数）。"""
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


def repair_message(run: Dict[str, Any], diff: Dict[str, Any],
                   others: List[str]) -> str:
    lines = [
        "链上差分回放验证失败。基线是实际链上执行（debug_traceTransaction），"
        "候选是用你的代码 + stateOverride 后的 debug_traceCall：",
        "- 交易 %s（函数 %s，selector %s）" % (
            run.get("tx_hash"), run.get("name") or "?", run.get("selector") or "?"),
        "- 实际返回值: %s" % (diff.get("baseline_output"),),
        "- 你的返回值: %s" % (diff.get("candidate_output"),),
        "- 实际 revert/error: %s" % (diff.get("baseline_error"),),
        "- 你的 revert/error: %s" % (diff.get("candidate_error"),),
        "- 存储变化一致: %s" % (diff.get("storage_equal"),),
    ]
    text = "\n".join(lines)
    if others:
        text += "\n\n同调用链上的相关函数（仅供参考）：\n\n" + "\n\n".join(others)
    text += "\n\n请找出根因，只修改上面这个函数并重新输出它（只输出 ```solidity ... ``` 代码块）。"
    return text


def _repair_failed(db: Database, gateway: LlmGateway, task_id: str,
                   runs: List[Dict[str, Any]]) -> bool:
    """对验证失败的 tx：修 entry 函数 + 直接 callee（最多 2 个）。"""
    functions = db.get_functions(task_id)
    by_key = {f["func_key"]: f for f in functions}
    sel_to_func = {(f.get("selector") or "").lower(): f
                   for f in functions if f.get("selector")}
    edges = db.get_call_edges(task_id)
    frows = {r["func_key"]: r for r in db.get_function_results(task_id)}

    changed = False
    seen = set()
    for run in runs:
        if run.get("passed"):
            continue
        sel = (run.get("selector") or "").lower()
        func = sel_to_func.get(sel)
        if not func:
            continue
        callees = [e["callee"] for e in edges if e["caller"] == func["func_key"]
                   and e["callee"] in by_key]
        chain = [func["func_key"]] + list(dict.fromkeys(callees))[:2]
        for fk in chain:
            if fk in seen:
                continue
            seen.add(fk)
            row = frows.get(fk)
            if not row or not (row.get("source") or "").strip():
                continue
            others = []
            for ok in chain:
                if ok == fk:
                    continue
                orow = frows.get(ok)
                of = by_key.get(ok) or {}
                if orow and orow.get("source"):
                    others.append("// %s (%s)\n%s" % (ok, of.get("name") or "", orow["source"]))
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": row.get("prompt") or ""},
                {"role": "assistant", "content": row.get("source") or ""},
                {"role": "user", "content": repair_message(run, run.get("diff") or {}, others)},
            ]
            try:
                resp = gateway.chat(messages)
                content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                new_code = extract_code(content)
                if new_code and new_code.strip() != (row.get("source") or "").strip():
                    repairs = int(row.get("repairs") or 0) + 1
                    db.save_function_source(task_id, fk, new_code, repairs=repairs)
                    row["source"] = new_code
                    changed = True
                    db.add_event(task_id, STAGE, "info",
                                 "validate repair: 已让 LLM 修改 %s (第 %d 次)" % (fk, repairs))
            except Exception as exc:  # noqa: BLE001
                db.add_event(task_id, STAGE, "error", "validate repair failed %s: %s" % (fk, exc))
    return changed


def run_validate(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 90)
    db.add_event(task_id, STAGE, "info", "validating via debug_traceCall + stateOverride")

    if task.get("chain_id") != 1:
        db.add_event(task_id, STAGE, "warn", "validation currently only supports chain 1")
        return {"skipped": True}
    if not settings.solid_rpc_url:
        db.add_event(task_id, STAGE, "warn", "SOLID_RPC_URL not configured, skip validation")
        return {"skipped": True}

    result = db.get_result(task_id)
    if not result or not result.get("source"):
        raise RuntimeError("no decompiled source to validate")

    traces = db.get_traces(task_id)
    targets = pick_traces(traces)
    if not targets:
        db.add_event(task_id, STAGE, "warn", "no traces to validate")
        return {"passed": 0, "total": 0}

    alchemy = AlchemyClient(settings)
    gateway = LlmGateway(settings)
    contract = task["address"].lower()

    baseline_cache: Dict[str, Tuple[Any, Any]] = {}
    tx_cache: Dict[str, Dict[str, Any]] = {}

    def get_baseline(tx_hash: str):
        if tx_hash not in baseline_cache:
            b_call = trace_tx(settings.solid_rpc_url, tx_hash, "callTracer",
                              {"withLog": True})
            b_pre = trace_tx(settings.solid_rpc_url, tx_hash, "prestateTracer",
                             {"diffMode": True})
            baseline_cache[tx_hash] = (b_call, b_pre)
        return baseline_cache[tx_hash]

    def get_tx(tx_hash: str):
        if tx_hash not in tx_cache:
            tx = alchemy.call(task["chain_id"], "eth_getTransactionByHash", [tx_hash])
            if not tx:
                raise RuntimeError("tx not found: %s" % tx_hash)
            tx_cache[tx_hash] = tx
        return tx_cache[tx_hash]

    final: Dict[str, Any] = {}
    for round_idx in range(MAX_VALIDATE_ROUNDS + 1):
        result = db.get_result(task_id)
        compiled = compile_source(result["source"])
        if not compiled.get("ok") or not compiled.get("deployed_bytecode"):
            raise RuntimeError("decompiled source does not compile")
        deployed = compiled["deployed_bytecode"]
        override = {contract: {"code": "0x" + deployed}}

        runs: List[Dict[str, Any]] = []
        for tr in targets:
            tx_hash = tr["tx_hash"]
            block_number = tr.get("block_number")
            try:
                tx = get_tx(tx_hash)
                if block_number is None:
                    block_number = int(tx.get("blockNumber") or "0x0", 16)
                call = build_call(tx)
                block = hex(max(0, int(block_number) - 1))

                b_call, b_pre = get_baseline(tx_hash)
                c_call = trace_call(settings.solid_rpc_url, call, block, "callTracer",
                                    {"withLog": True}, override)
                c_pre = trace_call(settings.solid_rpc_url, call, block, "prestateTracer",
                                   {"diffMode": True}, override)

                cmp = compare(b_call, c_call, b_pre, c_pre, contract)
                diff = cmp["diff"]
                diff["storage_equal"] = bool(cmp["storage_match"])
                runs.append({
                    "tx_hash": tx_hash,
                    "selector": tr.get("selector"),
                    "block_number": int(block_number),
                    "passed": bool(cmp["passed"]),
                    "error_match": cmp["error_match"],
                    "output_match": cmp["output_match"],
                    "storage_match": cmp["storage_match"],
                    "logs_match": cmp["logs_match"],
                    "diff": diff,
                })
                db.add_event(task_id, STAGE, "info",
                             "validate %s -> %s" % (tx_hash[:12], "PASS" if cmp["passed"] else "FAIL"),
                             {"output_match": cmp["output_match"],
                              "storage_match": cmp["storage_match"],
                              "error_match": cmp["error_match"]})
            except Exception as exc:  # noqa: BLE001
                runs.append({
                    "tx_hash": tx_hash, "selector": tr.get("selector"),
                    "block_number": int(block_number or 0), "passed": False,
                    "error_match": False, "output_match": False, "storage_match": False,
                    "logs_match": False, "diff": {"error": str(exc)[:500]},
                })
                db.add_event(task_id, STAGE, "error", "validate %s failed: %s" % (tx_hash, exc))

        db.clear_validation_runs(task_id)
        for r in runs:
            db.add_validation_run(task_id, r["tx_hash"], r["block_number"], r["passed"], r["diff"])

        passed_n = sum(1 for r in runs if r["passed"])
        total = len(runs)
        confidence = round(passed_n / total, 3) if total else None
        validation = {
            "passed": passed_n, "total": total, "confidence": confidence,
            "round": round_idx,
            "runs": [{k: r.get(k) for k in ("tx_hash", "selector", "passed", "error_match",
                                             "output_match", "storage_match", "logs_match")}
                     for r in runs],
        }
        db.update_result_validation(task_id, validation, confidence)
        db.update_stage(task_id, STAGE, 90 + min(9, round_idx * 3))
        final = {"passed": passed_n, "total": total, "confidence": confidence,
                 "rounds": round_idx}
        log.info("task %s: validate round %d -> %d/%d", task_id, round_idx, passed_n, total)

        if passed_n == total or round_idx == MAX_VALIDATE_ROUNDS:
            break

        # ---- 验证失败：LLM 修复 → 重新聚合编译 → 再验证 ----
        changed = _repair_failed(db, gateway, task_id, runs)
        if not changed:
            db.add_event(task_id, STAGE, "warn", "validate failed but no function repaired")
            break
        run_aggregate(db, settings, task)
        db.update_stage(task_id, STAGE, 90)

    db.add_event(task_id, STAGE, "info",
                 "validate: %d/%d passed (confidence=%s)" % (
                     final.get("passed", 0), final.get("total", 0), final.get("confidence")),
                 final)
    return final
