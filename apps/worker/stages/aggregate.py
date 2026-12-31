"""Stage: aggregate — 拼完整合约 → solc 编译 → 局部修复 → results。"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Tuple

from packages.core.db import Database
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT, function_label
from packages.core.proxy import render_proxy_source
from packages.core.solc import compile_source
from packages.core.validation import validate_function_source

log = logging.getLogger("llm-decompile.worker.aggregate")

STAGE = "aggregate"
CONTRACT_NAME = "Decompiled"
MAX_REPAIR_ROUNDS = 3

HEADER = """// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

contract Decompiled {
    function _sload(uint256 slot) internal view returns (uint256 value) {
        assembly { value := sload(slot) }
    }

    function _sstore(uint256 slot, uint256 value) internal {
        assembly { sstore(slot, value) }
    }

    function _tload(uint256 slot) internal view returns (uint256 value) {
        assembly { value := tload(slot) }
    }

    function _tstore(uint256 slot, uint256 value) internal {
        assembly { tstore(slot, value) }
    }
"""

FOOTER = "\n}\n"


_SIG_RE = re.compile(r"function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)")


def collect_signatures(sources: Dict[str, str]) -> List[str]:
    """从已生成的函数代码里提取 `name(params)`，供修复时对齐签名。"""
    out: List[str] = []
    seen = set()
    for code in sources.values():
        m = _SIG_RE.search(code or "")
        if not m:
            continue
        sig = "%s(%s)" % (m.group(1), " ".join(m.group(2).split()))
        if sig not in seen:
            seen.add(sig)
            out.append(sig)
    return out


def build_contract(functions: List[Dict[str, Any]],
                   sources: Dict[str, str],
                   proxy_source: str = "") -> Tuple[str, Dict[str, Tuple[int, int]]]:
    """拼完整合约源码；返回 (text, {func_key: (start_offset, end_offset)})。"""
    parts: List[str] = [HEADER]
    pos = len(HEADER)
    spans: Dict[str, Tuple[int, int]] = {}
    for func in functions:
        key = func["func_key"]
        code = (sources.get(key) or "").strip()
        if not code:
            continue
        title = "\n    // ---- %s | %s ----\n" % (function_label(func), key)
        body = code + "\n"
        start = pos + len(title)
        parts.append(title)
        parts.append(body)
        pos += len(title) + len(body)
        spans[key] = (start, pos)
    parts.append(FOOTER)
    if proxy_source.strip():
        parts.append("\n" + proxy_source.strip() + "\n")
    return "".join(parts), spans


def failed_function_keys(rows: List[Dict[str, Any]]) -> List[str]:
    """source 为空 or 带 error 的 func_key —— 需要回 llm 重新生成。"""
    return sorted(
        r["func_key"] for r in rows
        if not (r.get("source") or "").strip() or r.get("error")
    )


def build_with_proxy(functions: List[Dict[str, Any]],
                     sources: Dict[str, str],
                     proxy_source: str) -> Tuple[str, Dict[str, Tuple[int, int]]]:
    """Backward-compatible wrapper used by repair/rollback logic."""
    return build_contract(functions, sources, proxy_source=proxy_source)


def _byte_to_char_offset(source: str, byte_offset: int) -> int:
    """Convert solc byte offset (UTF-8) into Python character offset."""
    raw = source.encode("utf-8")
    offset = max(0, min(int(byte_offset), len(raw)))
    return len(raw[:offset].decode("utf-8", errors="ignore"))


def affected_keys(errors: List[Dict[str, Any]],
                  spans: Dict[str, Tuple[int, int]],
                  source: str = "") -> List[str]:
    """Map solc sourceLocation offsets to generated function keys.

    solc reports UTF-8 byte offsets while Python string offsets are Unicode
    character offsets. Chinese comments in generated code make these differ;
    converting before span lookup avoids repairing the wrong function.
    """
    keys = set()
    for err in errors:
        start = err.get("start")
        if start is None:
            continue
        char_start = _byte_to_char_offset(source, int(start)) if source else int(start)
        for key, (a, b) in spans.items():
            if a <= char_start <= b:
                keys.add(key)
                break
    return sorted(keys)


def run_aggregate(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 80)
    db.add_event(task_id, STAGE, "info", "aggregating contract + solc compile")

    functions = db.get_functions(task_id)
    rows = db.get_function_results(task_id)
    by_key = {r["func_key"]: r for r in rows}
    sources = {k: (r.get("source") or "") for k, r in by_key.items()}
    proxy_info = task.get("proxy") or {}
    if not proxy_info and task.get("is_proxy"):
        proxy_info = {
            "is_proxy": True,
            "proxy_type": task.get("proxy_type"),
            "implementation_address": task.get("implementation_address"),
            "beacon_address": task.get("beacon_address"),
            "resolved_targets": task.get("proxy_targets") or [],
            "facets": task.get("proxy_targets") or [],
        }
    proxy_source = render_proxy_source(proxy_info) if proxy_info.get("is_proxy") else ""

    gateway = LlmGateway(settings)
    text = ""
    compile_res: Dict[str, Any] = {"ok": False, "errors": [{"message": "not compiled"}], "abi": None}
    repair_rounds = 0

    for attempt in range(MAX_REPAIR_ROUNDS + 1):
        text, spans = build_contract(functions, sources, proxy_source=proxy_source)
        compile_res = compile_source(text, contract_name=CONTRACT_NAME)
        if compile_res.get("ok"):
            break
        if attempt >= MAX_REPAIR_ROUNDS:
            break

        errors = compile_res.get("errors") or []
        bad = affected_keys(errors, spans, text)
        if not bad:
            db.add_event(task_id, STAGE, "warn",
                         "compile errors not mapped to any function: %s" % [e.get("message") for e in errors][:3])
            break

        err_text = "\n".join((e.get("formatted") or e.get("message") or "") for e in errors)[:2000]
        sigs_text = "\n".join("- " + sig for sig in collect_signatures(sources))
        for key in bad:
            row = by_key.get(key)
            if not row:
                continue
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": row.get("prompt") or ""},
                {"role": "assistant", "content": sources.get(key, "")},
                {"role": "user", "content":
                    "上面的函数在 solc 编译时报错：\n%s\n\n"
                    "当前合约里已生成的函数签名（调用时参数顺序与类型必须一致）：\n%s\n\n"
                    "请只修改这个函数并重新输出它（只输出 ```solidity ... ``` 代码块）。"
                    % (err_text, sigs_text)},
            ]
            try:
                resp = gateway.chat(messages)
                content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                new_code = extract_code(content)
                if new_code:
                    validation_errors = validate_function_source(new_code)
                    if validation_errors:
                        db.add_event(task_id, STAGE, "warn",
                                     "repair rejected %s: %s" % (
                                         key, "; ".join(validation_errors)[:500]))
                        continue
                    sources[key] = new_code
                    repairs = int(row.get("repairs") or 0) + 1
                    row["repairs"] = repairs
                    db.save_function_source(task_id, key, new_code, repairs=repairs)
            except Exception as exc:  # noqa: BLE001
                db.add_event(task_id, STAGE, "error", "repair failed %s: %s" % (key, exc))

        repair_rounds += 1
        db.update_stage(task_id, STAGE, 80 + min(9, repair_rounds * 3))

    compiled = bool(compile_res.get("ok"))
    errors = compile_res.get("errors") or []
    missing_keys = sorted(
        key for key in sources
        if any(f.get("func_key") == key for f in functions)
        and not (sources.get(key) or "").strip()
    )
    if missing_keys and not any("missing" in (e.get("message") or "").lower() for e in errors):
        errors.append({"message": "missing function sources: %s" % ", ".join(missing_keys)})
    db.save_result(
        task_id, code_hash=task.get("code_hash") or "", contract_name=CONTRACT_NAME,
        source=text, abi=compile_res.get("abi"), confidence=None, compiled=compiled,
        validation=None,
        artifacts={
            "repair_rounds": repair_rounds,
            "functions": sum(1 for v in sources.values() if v),
            "compile_errors": [e.get("message") for e in errors][:5],
            "via_ir": bool(compile_res.get("via_ir")),
            "proxy": task.get("proxy"),
            "proxy_source": proxy_source,
            "analysis_code_hash": task.get("analysis_code_hash"),
        },
    )
    # Checkpoint: a compile failure with missing/failed function sources rewinds
    # to `llm` so the next attempt regenerates them; otherwise stay at aggregate.
    failed_keys = failed_function_keys(db.get_function_results(task_id))
    if not compiled and failed_keys:
        db.set_checkpoint(task_id, "llm", 60)
        db.add_event(task_id, STAGE, "warn",
                     "checkpoint rewind to llm: %s" % ", ".join(failed_keys[:10]))
    else:
        db.set_checkpoint(task_id, STAGE, 80)
    db.add_event(task_id, STAGE, "info",
                 "aggregate: compiled=%s functions=%d repairs=%d" % (
                     compiled, sum(1 for v in sources.values() if v), repair_rounds),
                 {"compiled": compiled, "repair_rounds": repair_rounds})
    log.info("task %s: aggregate compiled=%s rounds=%d", task_id, compiled, repair_rounds)
    return {"compiled": compiled, "repair_rounds": repair_rounds}
