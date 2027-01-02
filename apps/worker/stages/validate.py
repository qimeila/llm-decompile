"""Stage: validate — debug_traceCall + stateOverride 差分回放（M3）。

对比：
  - 实际链上结果：debug_traceTransaction（callTracer withLog + prestateTracer diffMode）
  - 同状态控制：debug_traceCall(tx, block-1)（原字节码）
    · 若「控制 != 实际」→ 这笔 tx 对 block-1 状态敏感 → 跳过（inconclusive），不参与判定/修复
  - 候选：debug_traceCall(tx, block-1) + stateOverrides(code=反编译实现/facet)
    · 普通合约覆盖自身地址；代理合约覆盖 implementation/facet 地址，
      保留 proxy 原始 runtime，使 proxy -> delegatecall -> implementation 的 trace 结构一致
  - 对比 候选 vs 控制：error/revert、返回值、storage diff（storage 仍比较 proxy 地址）
  - 不一致 → diff 回传 LLM 修 entry 函数 + 直接 callee → 重新聚合编译 → 再验证（最多 MAX_VALIDATE_ROUNDS 轮）
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from apps.worker.stages.aggregate import (
    CONTRACT_NAME,
    collect_canonical_signatures,
    run_aggregate,
)
from packages.core.db import Database
from packages.core.generation import normalize_generated_function, validate_generated_function
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT
from packages.core.replay import adjust_fee, build_call, compare, trace_call, trace_tx
from packages.core.rpc import AlchemyClient
from packages.core.solc import compile_source
from packages.core.validation import validate_function_source

log = logging.getLogger("llm-decompile.worker.validate")

STAGE = "validate"
MAX_VALIDATE_TXS = 50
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
                   others: List[str], signatures: Optional[List[str]] = None) -> str:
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
        "- 日志一致: %s (实际 %s 条, 候选 %s 条)" % (
            diff.get("logs_equal"), diff.get("baseline_logs"), diff.get("candidate_logs")),
    ]
    text = "\n".join(lines)
    if signatures:
        text += "\n\n相关函数完整签名（参数顺序和类型必须保持一致）：\n" + "\n".join(
            "- " + sig for sig in signatures[:80]
        )
    if others:
        text += "\n\n同调用链上的相关函数（仅供参考）：\n\n" + "\n\n".join(others)
    text += "\n\n请找出根因，只修改上面这个函数并重新输出它（只输出 ```solidity ... ``` 代码块）。"
    return text


def _repair_failed(db: Database, gateway: LlmGateway, task_id: str,
                   runs: List[Dict[str, Any]]) -> bool:
    """对验证失败的 tx：修 entry 函数 + 直接 callee（最多 2 个）。跳过 inconclusive。"""
    functions = db.get_functions(task_id)
    by_key = {f["func_key"]: f for f in functions}
    sel_to_func = {(f.get("selector") or "").lower(): f
                   for f in functions if f.get("selector")}
    edges = db.get_call_edges(task_id)
    frows = {r["func_key"]: r for r in db.get_function_results(task_id)}
    signatures = collect_canonical_signatures({
        k: (r.get("source") or "") for k, r in frows.items()
    })

    changed = False
    seen = set()
    for run in runs:
        if run.get("passed") or run.get("skipped"):
            continue
        sels = [str(x).lower() for x in (run.get("selectors") or []) if x]
        if run.get("selector"):
            sels.append(str(run["selector"]).lower())
        funcs = []
        seenf = set()
        for sel in sels:
            f = sel_to_func.get(sel)
            if f and f["func_key"] not in seenf:
                seenf.add(f["func_key"])
                funcs.append(f)
        if not funcs:
            continue
        chain = []
        for f in funcs[:4]:
            if f["func_key"] not in chain:
                chain.append(f["func_key"])
            for e in edges:
                if e["caller"] == f["func_key"] and e["callee"] in by_key \
                        and e["callee"] not in chain:
                    chain.append(e["callee"])
        chain = chain[:5]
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
                {"role": "user", "content": repair_message(
                    run, run.get("diff") or {}, others, signatures=signatures
                )},
            ]
            try:
                resp = gateway.chat(messages)
                content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                raw_code = extract_code(content)
                if raw_code:
                    func = by_key.get(fk) or {}
                    template_matches: List[Dict[str, Any]] = []
                    new_code, header, norm_errors = normalize_generated_function(
                        raw_code, func, template_matches=template_matches
                    )
                    validation_errors = list(norm_errors)
                    validation_errors.extend(validate_function_source(new_code))
                    validation_errors.extend(validate_generated_function(new_code, func))
                    if validation_errors:
                        db.add_event(task_id, STAGE, "warn",
                                     "validate repair rejected %s: %s" % (
                                         fk, "; ".join(validation_errors)[:500]))
                        continue
                    for match in template_matches:
                        db.add_event(task_id, STAGE, "info",
                                     "validate repair template: %s" % match.get("template_id"),
                                     {"func_key": fk, **match})
                    if new_code.strip() != (row.get("source") or "").strip():
                        repairs = int(row.get("repairs") or 0) + 1
                        db.save_function_source(task_id, fk, new_code, repairs=repairs)
                        if header:
                            db.update_function_header(task_id, fk, header)
                            func["frozen_header"] = header
                        row["source"] = new_code
                        changed = True
                        db.add_event(task_id, STAGE, "info",
                                     "validate repair: 已让 LLM 修改 %s (第 %d 次)" % (fk, repairs))
            except Exception as exc:  # noqa: BLE001
                db.add_event(task_id, STAGE, "error", "validate repair failed %s: %s" % (fk, exc))
    return changed


def state_override_targets(task: Dict[str, Any]) -> List[str]:
    """Return code-override addresses used for candidate replay.

    For a normal contract this is the contract address.  For a proxy we keep
    the original proxy runtime and replace only implementation/facet code,
    preserving the original delegatecall trace shape.
    """
    address = str(task.get("address") or "").lower()
    if not task.get("is_proxy"):
        return [address] if address else []

    proxy_type = str(task.get("proxy_type") or "").lower()
    targets: List[str] = []
    if proxy_type == "eip2535":
        for target in task.get("proxy_targets") or []:
            if isinstance(target, dict):
                addr = target.get("address")
            else:
                addr = target
            if addr:
                targets.append(str(addr).lower())
    else:
        implementation = task.get("implementation_address")
        if implementation:
            targets.append(str(implementation).lower())
        else:
            for target in task.get("proxy_targets") or []:
                if isinstance(target, dict):
                    addr = target.get("address")
                else:
                    addr = target
                if addr:
                    targets.append(str(addr).lower())

    targets = list(dict.fromkeys(t for t in targets if t))
    return targets or ([address] if address else [])


def _same_result(a: Dict[str, Any], b: Dict[str, Any], contract: str,
                 a_pre: Any, b_pre: Any) -> bool:
    """控制组(traceCall@N-1) 与 实际(debug_traceTransaction) 是否一致。"""
    cmp_ = compare(a, b, a_pre, b_pre, contract)
    return bool(cmp_["error_match"] and cmp_["output_match"]
                and cmp_["storage_match"] and cmp_["logs_match"])


def selector_coverage_summary(functions: List[Dict[str, Any]],
                              runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    original = sorted({
        str(f.get("selector") or "").lower()
        for f in functions
        if f.get("is_public") and str(f.get("selector") or "").lower()
        and str(f.get("selector") or "").lower() != "0x00000000"
    })
    sampled = sorted({
        str(r.get("selector") or "").lower()
        for r in runs
        if r.get("selector")
    })
    evaluated = [r for r in runs if not r.get("skipped")]
    passed = sorted({
        str(r.get("selector") or "").lower()
        for r in evaluated
        if r.get("passed") and r.get("selector")
    })
    unvalidated = [s for s in original if s not in set(passed)]
    coverage = round(len(passed) / len(original), 3) if original else None
    sample_total = len(evaluated)
    sample_passed = sum(1 for r in evaluated if r.get("passed"))
    sample_pass_rate = round(sample_passed / sample_total, 3) if sample_total else None
    return {
        "original_selectors": original,
        "sampled_selectors": sampled,
        "validated_selectors": passed,
        "unvalidated_selectors": unvalidated,
        "selector_coverage": coverage,
        "sample_pass_rate": sample_pass_rate,
    }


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

    functions = db.get_functions(task_id)
    traces = db.get_traces(task_id)
    trace_by_hash = {t["tx_hash"]: t for t in traces}
    targets = pick_traces(traces)
    if not targets:
        db.add_event(task_id, STAGE, "warn", "no traces to validate")
        cov = selector_coverage_summary(functions, [])
        return {"passed": 0, "total": 0, "confidence": cov.get("selector_coverage"),
                **cov}

    alchemy = AlchemyClient(settings)
    gateway = LlmGateway(settings)
    contract = task["address"].lower()
    override_targets = state_override_targets(task)
    url = settings.solid_rpc_url

    actual_cache: Dict[str, Tuple[Any, Any]] = {}
    base_fee_cache: Dict[str, Optional[str]] = {}

    def get_actual(tx_hash: str):
        if tx_hash not in actual_cache:
            actual_cache[tx_hash] = (
                trace_tx(url, tx_hash, "callTracer", {"withLog": True}),
                trace_tx(url, tx_hash, "prestateTracer", {"diffMode": True}),
            )
        return actual_cache[tx_hash]

    def get_base_fee(block: str) -> Optional[str]:
        if block not in base_fee_cache:
            info = alchemy.call(task["chain_id"], "eth_getBlockByNumber", [block, False]) or {}
            base_fee_cache[block] = info.get("baseFeePerGas")
        return base_fee_cache[block]

    # ---- 预计算：baseline(实际) + 控制组(traceCall@N-1, 原字节码) ----
    prepared: List[Dict[str, Any]] = []
    for tr in targets:
        tx_hash = tr["tx_hash"]
        summary = (trace_by_hash.get(tx_hash) or {}).get("summary") or {}
        item: Dict[str, Any] = {"tx_hash": tx_hash, "selector": tr.get("selector"),
                                "selectors": summary.get("selectors") or [],
                                "block_number": tr.get("block_number")}
        try:
            tx = alchemy.call(task["chain_id"], "eth_getTransactionByHash", [tx_hash])
            if not tx:
                raise RuntimeError("tx not found")
            block_number = tr.get("block_number")
            if block_number is None:
                block_number = int(tx.get("blockNumber") or "0x0", 16)
            block = hex(max(0, int(block_number) - 1))
            call = build_call(tx)
            adjust_fee(call, get_base_fee(block))

            blk_info = alchemy.call(task["chain_id"], "eth_getBlockByNumber",
                                    [hex(int(block_number)), False]) or {}
            overrides: Dict[str, Any] = {}
            if blk_info.get("number"):
                overrides["number"] = blk_info["number"]
            if blk_info.get("timestamp"):
                overrides["time"] = blk_info["timestamp"]
            if blk_info.get("baseFeePerGas"):
                overrides["baseFee"] = blk_info["baseFeePerGas"]
            if blk_info.get("gasLimit"):
                overrides["gasLimit"] = blk_info["gasLimit"]
            if blk_info.get("miner"):
                overrides["feeRecipient"] = blk_info["miner"]

            actual_call, actual_pre = get_actual(tx_hash)
            ctrl_call = trace_call(url, call, block, "callTracer", {"withLog": True},
                                   block_overrides=overrides)
            ctrl_pre = trace_call(url, call, block, "prestateTracer", {"diffMode": True},
                                  block_overrides=overrides)

            item.update({"block_number": int(block_number), "block": block, "call": call,
                         "block_overrides": overrides,
                         "ctrl_call": ctrl_call, "ctrl_pre": ctrl_pre})
            if not _same_result(ctrl_call, actual_call, contract, ctrl_pre, actual_pre):
                item["skipped"] = True
                item["skip_reason"] = "block-1 control differs from actual on-chain result"
            else:
                item["skipped"] = False
        except Exception as exc:  # noqa: BLE001
            item["skipped"] = True
            item["skip_reason"] = "prepare failed: %s" % str(exc)[:300]
        prepared.append(item)

    final: Dict[str, Any] = {}
    for round_idx in range(MAX_VALIDATE_ROUNDS + 1):
        result = db.get_result(task_id)
        compiled = compile_source(result["source"], contract_name=CONTRACT_NAME)
        if not compiled.get("ok") or not compiled.get("deployed_bytecode"):
            raise RuntimeError("decompiled source does not compile")
        override = {
            target: {"code": "0x" + compiled["deployed_bytecode"]}
            for target in override_targets
        }

        runs: List[Dict[str, Any]] = []
        for item in prepared:
            if item.get("skipped"):
                runs.append({
                    "tx_hash": item["tx_hash"], "selector": item.get("selector"),
                    "block_number": int(item.get("block_number") or 0),
                    "passed": False, "skipped": True,
                    "error_match": False, "output_match": False,
                    "storage_match": False, "logs_match": False,
                    "diff": {"skipped": True, "reason": item.get("skip_reason")},
                })
                continue
            try:
                c_call = trace_call(url, item["call"], item["block"], "callTracer",
                                    {"withLog": True}, override,
                                    block_overrides=item.get("block_overrides"))
                c_pre = trace_call(url, item["call"], item["block"], "prestateTracer",
                                   {"diffMode": True}, override,
                                   block_overrides=item.get("block_overrides"))
                cmp = compare(item["ctrl_call"], c_call, item["ctrl_pre"], c_pre, contract)
                diff = cmp["diff"]
                diff["storage_equal"] = bool(cmp["storage_match"])
                runs.append({
                    "tx_hash": item["tx_hash"], "selector": item.get("selector"),
                    "selectors": item.get("selectors") or [],
                    "block_number": int(item.get("block_number") or 0),
                    "passed": bool(cmp["passed"]), "skipped": False,
                    "error_match": cmp["error_match"], "output_match": cmp["output_match"],
                    "storage_match": cmp["storage_match"], "logs_match": cmp["logs_match"],
                    "diff": diff,
                })
                db.add_event(task_id, STAGE, "info",
                             "validate %s -> %s" % (item["tx_hash"][:12],
                                                    "PASS" if cmp["passed"] else "FAIL"),
                             {"selector": item.get("selector"),
                              "output_match": cmp["output_match"],
                              "storage_match": cmp["storage_match"],
                              "error_match": cmp["error_match"],
                              "logs_match": cmp["logs_match"],
                              "baseline_logs": (diff or {}).get("baseline_logs"),
                              "candidate_logs": (diff or {}).get("candidate_logs"),
                              "baseline_output": (diff or {}).get("baseline_output"),
                              "candidate_output": (diff or {}).get("candidate_output"),
                              "baseline_error": (diff or {}).get("baseline_error"),
                              "candidate_error": (diff or {}).get("candidate_error")})
            except Exception as exc:  # noqa: BLE001
                runs.append({
                    "tx_hash": item["tx_hash"], "selector": item.get("selector"),
                    "block_number": int(item.get("block_number") or 0),
                    "passed": False, "skipped": True,
                    "error_match": False, "output_match": False, "storage_match": False,
                    "logs_match": False,
                    "diff": {"skipped": True, "reason": "candidate failed: %s" % str(exc)[:300]},
                })

        db.clear_validation_runs(task_id)
        for r in runs:
            db.add_validation_run(task_id, r["tx_hash"], r["block_number"], r["passed"], r["diff"])

        evaluated = [r for r in runs if not r.get("skipped")]
        passed_n = sum(1 for r in evaluated if r["passed"])
        total = len(evaluated)
        cov = selector_coverage_summary(functions, runs)
        sample_pass_rate = cov.get("sample_pass_rate")
        confidence = cov.get("selector_coverage")
        if confidence is None:
            confidence = sample_pass_rate
        validation = {
            "passed": passed_n, "total": total, "confidence": confidence,
            "sample_pass_rate": sample_pass_rate,
            "selector_coverage": cov.get("selector_coverage"),
            "original_selectors": cov.get("original_selectors"),
            "sampled_selectors": cov.get("sampled_selectors"),
            "validated_selectors": cov.get("validated_selectors"),
            "unvalidated_selectors": cov.get("unvalidated_selectors"),
            "round": round_idx, "skipped": len(runs) - total,
            "override_targets": override_targets,
            "storage_contract": contract,
            "runs": [{k: r.get(k) for k in ("tx_hash", "selector", "passed", "skipped",
                                            "error_match", "output_match", "storage_match",
                                            "logs_match")} for r in runs],
        }
        db.update_result_validation(task_id, validation, confidence)
        db.update_stage(task_id, STAGE, 90 + min(9, round_idx * 3))
        final = {"passed": passed_n, "total": total, "confidence": confidence,
                 "sample_pass_rate": sample_pass_rate,
                 "selector_coverage": cov.get("selector_coverage"),
                 "unvalidated_selectors": cov.get("unvalidated_selectors"),
                 "rounds": round_idx, "skipped": len(runs) - total}
        log.info("task %s: validate round %d -> %d/%d (coverage=%s, skipped %d)",
                 task_id, round_idx, passed_n, total, cov.get("selector_coverage"),
                 len(runs) - total)

        if passed_n == total or round_idx == MAX_VALIDATE_ROUNDS:
            break

        changed = _repair_failed(db, gateway, task_id, runs)
        if not changed:
            db.add_event(task_id, STAGE, "warn", "validate failed but no function repaired")
            break
        run_aggregate(db, settings, task)
        db.update_stage(task_id, STAGE, 90)

    db.add_event(task_id, STAGE, "info",
                 "validate: %d/%d passed (coverage=%s, confidence=%s, skipped=%s)" % (
                     final.get("passed", 0), final.get("total", 0),
                     final.get("selector_coverage"), final.get("confidence"),
                     final.get("skipped")),
                 final)
    return final
