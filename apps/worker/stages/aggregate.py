"""Stage: aggregate — 拼完整合约 → solc 编译 → 局部修复 → results。"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Tuple

from packages.core.db import Database
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT, function_label
from packages.core.dispatch import (
    abi_metadata_check,
    event_declarations,
    function_signature,
    make_fallback_internal,
    make_route,
    parse_function,
    render_fallback_router,
    selector_coverage,
)
from packages.core.generation import normalize_generated_function, validate_generated_function
from packages.core.parsers.gigahorse import normalize_selector
from packages.core.signature_utils import parse_signature
from packages.core.templates import REENTRANCY_GUARD_HEADER, proxy_template_info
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
""" + REENTRANCY_GUARD_HEADER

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


def build_contract_with_meta(functions: List[Dict[str, Any]],
                             sources: Dict[str, str],
                             proxy_source: str = ""
                             ) -> Tuple[str, Dict[str, Tuple[int, int]], Dict[str, Any]]:
    """Assemble the contract and generate selector-preserving fallback routes.

    A generated function whose name/parameter list does not reproduce the
    original selector is converted to an internal function.  A single fallback
    dispatcher then decodes calldata and calls it by the original ``msg.sig``.
    This keeps trace/stateOverride dispatch valid even when a function name is
    unknown.
    """
    transformed: Dict[str, str] = {}
    normalized: Dict[str, str] = {}
    routes: List[Dict[str, Any]] = []
    route_selectors: List[str] = []
    fallback_key = None
    fallback_impl = None
    parse_errors: List[Dict[str, Any]] = []
    template_matches: List[Dict[str, Any]] = []

    # First pass: freeze/restore signatures and decide which functions need
    # fallback dispatch.
    for func in functions:
        key = func.get("func_key")
        code = (sources.get(key) or "").strip()
        if not key or not code:
            continue
        template_before = len(template_matches)
        code, _header, norm_errors = normalize_generated_function(
            code, func, template_matches=template_matches
        )
        for match in template_matches[template_before:]:
            match["func_key"] = key
        if norm_errors:
            parse_errors.append({"func_key": key, "message": "; ".join(norm_errors)[:300]})
        normalized[key] = code
        # A resolved public function with a signature mismatch must not be
        # hidden behind a fallback route; leave it exposed so selector/ABI
        # coverage fails and the repair loop fixes its signature.
        if norm_errors and func.get("is_public") and parse_signature(str(func.get("name") or "")):
            continue
        parsed = parse_function(code)
        if not parsed:
            if func.get("is_public"):
                parse_errors.append({"func_key": key, "message": "unparseable public function"})
            continue
        if parsed.kind == "fallback":
            fallback_key = key
            continue
        if parsed.kind == "receive":
            continue

        selector = normalize_selector(func.get("selector"))
        if not (func.get("is_public") and selector and selector != "0x00000000"):
            continue
        actual = parsed.selector
        if actual == selector:
            continue

        internal_source, route = make_route(func, code, parsed)
        if not internal_source or not route:
            parse_errors.append({"func_key": key,
                                 "message": "cannot build fallback route for %s" % selector})
            continue
        transformed[key] = internal_source
        if selector not in route_selectors:
            routes.append(route)
            route_selectors.append(selector)

    # The original fallback body is preserved behind the generated dispatcher.
    if routes and fallback_key:
        fallback_code = (normalized.get(fallback_key) or (sources.get(fallback_key) or "")).strip()
        fallback_parsed = parse_function(fallback_code)
        internal_fallback = make_fallback_internal(
            fallback_code, fallback_parsed, name="_decompiled_fallback"
        )
        if internal_fallback:
            transformed[fallback_key] = internal_fallback
            fallback_impl = "_decompiled_fallback"
        else:
            parse_errors.append({"func_key": fallback_key,
                                 "message": "cannot preserve original fallback"})

    parts: List[str] = [HEADER]
    pos = len(HEADER)
    events = event_declarations(functions)
    if events:
        event_block = "\n" + "\n".join("    " + event for event in events) + "\n"
        parts.append(event_block)
        pos += len(event_block)
    spans: Dict[str, Tuple[int, int]] = {}
    for func in functions:
        key = func.get("func_key")
        code = (transformed.get(key) or normalized.get(key) or (sources.get(key) or "")).strip()
        if not code:
            continue
        title = "\n    // ---- %s | %s ----\n" % (function_label(func), key)
        body = code + "\n"
        start = pos + len(title)
        parts.append(title)
        parts.append(body)
        pos += len(title) + len(body)
        spans[key] = (start, pos)

    router = render_fallback_router(routes, fallback_impl=fallback_impl)
    if router:
        parts.append("\n    // ---- selector fallback dispatcher ----\n")
        parts.append("    " + router.replace("\n", "\n    ") + "\n")
    parts.append(FOOTER)
    if proxy_source.strip():
        parts.append("\n" + proxy_source.strip() + "\n")

    meta = {
        "routes": routes,
        "route_selectors": route_selectors,
        "parse_errors": parse_errors,
        "event_declarations": events,
        "template_matches": template_matches,
        "fallback_impl": fallback_impl,
    }
    return "".join(parts), spans, meta


def build_contract(functions: List[Dict[str, Any]],
                   sources: Dict[str, str],
                   proxy_source: str = "") -> Tuple[str, Dict[str, Tuple[int, int]]]:
    """Backward-compatible two-value wrapper."""
    text, spans, _ = build_contract_with_meta(functions, sources, proxy_source=proxy_source)
    return text, spans


def collect_canonical_signatures(sources: Dict[str, str]) -> List[str]:
    """Return canonical ``name(types)`` signatures for repair prompts."""
    out: List[str] = []
    seen = set()
    for code in sources.values():
        parsed = parse_function(code or "")
        if not parsed or parsed.kind != "function" or not parsed.name:
            continue
        sig = function_signature({
            "func_key": "?",
            "name": parsed.name + "(" + ",".join(parsed.params) + ")",
        })
        if sig and sig not in seen:
            seen.add(sig)
            out.append(sig)
    return out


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
    funcs_by_key = {f["func_key"]: f for f in functions}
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
    proxy_template = proxy_template_info(proxy_info) if proxy_info.get("is_proxy") else None
    if proxy_template:
        db.add_event(task_id, STAGE, "info",
                     "proxy shell template selected: %s" % proxy_template.get("id"),
                     {"template": proxy_template})
        log.info("task %s: proxy template %s", task_id, proxy_template.get("id"))

    gateway = LlmGateway(settings)
    text = ""
    compile_res: Dict[str, Any] = {"ok": False, "errors": [{"message": "not compiled"}], "abi": None}
    meta: Dict[str, Any] = {}
    coverage: Dict[str, Any] = {}
    metadata_check: Dict[str, Any] = {}
    repair_rounds = 0

    for attempt in range(MAX_REPAIR_ROUNDS + 1):
        text, spans, meta = build_contract_with_meta(functions, sources, proxy_source=proxy_source)
        if meta.get("template_matches"):
            db.add_event(task_id, STAGE, "info",
                         "vendored templates applied: %d" % len(meta["template_matches"]),
                         {"templates": meta["template_matches"]})
        compile_res = compile_source(text, contract_name=CONTRACT_NAME)
        coverage = {}
        if compile_res.get("ok"):
            coverage = selector_coverage(
                functions, compile_res.get("abi"), meta.get("route_selectors") or []
            )
            metadata_check = abi_metadata_check(functions, compile_res.get("abi"))
            db.add_event(task_id, STAGE, "info",
                         "aggregate attempt %d: compile_ok=%s" % (attempt + 1, compile_res.get("ok")),
                         {"compile_errors": [e.get("message") for e in (compile_res.get("errors") or [])][:5],
                          "selector_coverage": coverage,
                          "abi_metadata_warnings": metadata_check.get("warnings") or [],
                          "template_matches": meta.get("template_matches") or [],
                          "event_declarations": meta.get("event_declarations") or []})
            if coverage.get("missing"):
                compile_res["ok"] = False
                compile_res["errors"] = list(compile_res.get("errors") or []) + [{
                    "message": "missing selector coverage: %s" % ", ".join(coverage["missing"][:10]),
                }]
            elif metadata_check.get("errors"):
                compile_res["ok"] = False
                details = [
                    "%s %s expected=%s actual=%s" % (
                        e.get("func_key"), e.get("field"), e.get("expected"), e.get("actual"))
                    for e in metadata_check["errors"][:5]
                ]
                compile_res["errors"] = list(compile_res.get("errors") or []) + [{
                    "message": "ABI metadata mismatch: %s" % "; ".join(details),
                }]
            else:
                break
        if attempt >= MAX_REPAIR_ROUNDS:
            break

        errors = compile_res.get("errors") or []
        bad = affected_keys(errors, spans, text)
        if not bad and coverage.get("missing_func_keys"):
            bad = list(coverage["missing_func_keys"])
        if not bad and metadata_check.get("func_keys"):
            bad = list(metadata_check["func_keys"])
        if not bad:
            db.add_event(task_id, STAGE, "warn",
                         "compile errors not mapped to any function: %s" % [e.get("message") for e in errors][:3])
            break

        err_text = "\n".join((e.get("formatted") or e.get("message") or "") for e in errors)[:2000]
        sigs_text = "\n".join("- " + sig for sig in collect_canonical_signatures(sources))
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
                    func = funcs_by_key.get(key) or {}
                    norm_code, header, norm_errors = normalize_generated_function(new_code, func)
                    validation_errors = list(norm_errors)
                    validation_errors.extend(validate_function_source(norm_code))
                    validation_errors.extend(validate_generated_function(norm_code, func))
                    if validation_errors:
                        db.add_event(task_id, STAGE, "warn",
                                     "repair rejected %s: %s" % (
                                         key, "; ".join(validation_errors)[:500]))
                        continue
                    sources[key] = norm_code
                    if header:
                        db.update_function_header(task_id, key, header)
                        func["frozen_header"] = header
                    repairs = int(row.get("repairs") or 0) + 1
                    row["repairs"] = repairs
                    db.save_function_source(task_id, key, norm_code, repairs=repairs)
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
            "selector_coverage": coverage,
            "abi_metadata_errors": metadata_check.get("errors") or [],
            "abi_metadata_warnings": metadata_check.get("warnings") or [],
            "template_matches": meta.get("template_matches") or [],
            "proxy_template": proxy_template,
            "selector_routes": len(meta.get("routes") or []),
            "selector_parse_errors": meta.get("parse_errors") or [],
            "event_declarations": len(meta.get("event_declarations") or []),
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
                 "selector coverage: %d/%d (fallback routes=%d)" % (
                     len((coverage or {}).get("original") or []) - len((coverage or {}).get("missing") or []),
                     len((coverage or {}).get("original") or []),
                     len(meta.get("routes") or [])),
                 {"coverage": coverage})
    db.add_event(task_id, STAGE, "info",
                 "aggregate: compiled=%s functions=%d repairs=%d" % (
                     compiled, sum(1 for v in sources.values() if v), repair_rounds),
                 {"compiled": compiled, "repair_rounds": repair_rounds})
    log.info("task %s: aggregate compiled=%s rounds=%d", task_id, compiled, repair_rounds)
    return {"compiled": compiled, "repair_rounds": repair_rounds}
