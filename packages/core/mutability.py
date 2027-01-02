"""Deterministic function mutability inference from TAC and call graph.

Bytecode-level inference is authoritative for ``payable`` (whether the entry
path contains a CALLVALUE guard) and for the write/read split used by
``view``/``pure``.  Heimdall/LLM mutability is only a low-confidence fallback
when no TAC is available.  Trace evidence can override a static payable guard
when a historical call is observed with non-zero value.
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

# EVM/TAC opcodes that definitely modify state or can do so in an external call.
WRITE_OPS = frozenset({
    "SSTORE", "TSTORE", "LOG0", "LOG1", "LOG2", "LOG3", "LOG4",
    "CREATE", "CREATE2", "SELFDESTRUCT", "CALL", "CALLCODE", "DELEGATECALL",
})

# Opcodes that read chain state or the execution environment.  Memory,
# calldata, constants and arithmetic are deliberately excluded.
READ_OPS = frozenset({
    "SLOAD", "TLOAD", "BALANCE", "SELFBALANCE", "EXTCODESIZE", "EXTCODECOPY",
    "EXTCODEHASH", "BLOCKHASH", "TIMESTAMP", "NUMBER", "COINBASE", "CHAINID",
    "BASEFEE", "GASLIMIT", "ORIGIN", "GASPRICE", "STATICCALL", "CALLER",
    "ADDRESS",
})

VALID_MUTABILITY = frozenset({"payable", "nonpayable", "view", "pure"})
_PUBLIC_WRITE_MUTABILITY = "nonpayable"


def _parse_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _statements(func: Dict[str, Any]) -> List[Dict[str, Any]]:
    value = _parse_json(func.get("tac"))
    if not isinstance(value, list):
        value = func.get("statements") or []
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _op_list(statements: Sequence[Dict[str, Any]]) -> List[str]:
    return [str(s.get("op") or "").upper() for s in statements]


def _has_callvalue_guard(statements: Sequence[Dict[str, Any]]) -> bool:
    """Detect the compiler's non-payable CALLVALUE/ISZERO/JUMPI/REVERT guard."""
    ops = _op_list(statements)
    for i, op in enumerate(ops):
        if op != "CALLVALUE":
            continue
        window = ops[i:i + 10]
        if "ISZERO" in window and "JUMPI" in window and "REVERT" in window:
            return True
    return False


def _normalise_selector(value: Any) -> Optional[str]:
    if not value:
        return None
    raw = str(value).strip().lower()
    if not raw.startswith("0x"):
        raw = "0x" + raw
    return raw


def _nonzero_hex(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, int):
        return value != 0
    raw = str(value).strip().lower()
    if not raw or raw in ("0x", "0"):
        return False
    try:
        return int(raw, 16) != 0 if raw.startswith("0x") else int(raw) != 0
    except ValueError:
        return False


def _trace_evidence(functions: Sequence[Dict[str, Any]],
                    traces: Optional[Sequence[Dict[str, Any]]]) -> Dict[str, Dict[str, bool]]:
    """Collect only high-signal trace evidence for each public selector."""
    by_selector: Dict[str, str] = {}
    for func in functions:
        if not func.get("is_public"):
            continue
        sel = _normalise_selector(func.get("selector"))
        if sel and sel != "0x00000000":
            by_selector[sel] = str(func.get("func_key"))

    out: Dict[str, Dict[str, bool]] = defaultdict(lambda: {"nonzero_value": False,
                                                           "storage_diff": False})
    for trace in traces or []:
        summary = _parse_json(trace.get("summary"))
        if not isinstance(summary, dict):
            continue
        selectors = [s for s in (summary.get("selectors") or []) if s]
        entry_sel = _normalise_selector(trace.get("selector") or summary.get("selector"))
        if entry_sel and entry_sel in by_selector and summary.get("storage"):
            out[by_selector[entry_sel]]["storage_diff"] = True
        for call in summary.get("calls") or []:
            if not isinstance(call, dict):
                continue
            sel = _normalise_selector(call.get("selector"))
            if sel in by_selector and _nonzero_hex(call.get("value")):
                out[by_selector[sel]]["nonzero_value"] = True
        # Some summaries carry only the top-level selector and no calls array.
        if entry_sel in by_selector and _nonzero_hex(trace.get("value")):
            out[by_selector[entry_sel]]["nonzero_value"] = True
    return out


def _classify(func: Dict[str, Any], *, writes: bool, reads: bool,
              unknown_internal: bool, payable: bool, has_tac: bool,
              trace_nonzero: bool, trace_storage: bool,
              hint: Optional[str]) -> Dict[str, Any]:
    is_public = bool(func.get("is_public"))
    name = str(func.get("name") or "").strip().lower()
    is_receive = name.startswith("receive")
    is_fallback = name.startswith("fallback")
    evidence: List[str] = []

    if not has_tac and not trace_nonzero and not trace_storage and not hint:
        return {
            "state_mutability": "payable" if is_receive else None,
            "source": "unknown",
            "confidence": "low",
            "evidence": ["no_tac"],
        }

    if is_receive:
        payable = True
        evidence.append("receive_is_payable")

    if trace_nonzero:
        payable = True
        evidence.append("trace_nonzero_value")
    if trace_storage:
        writes = True
        evidence.append("trace_storage_diff")

    if not has_tac and not trace_nonzero and not trace_storage:
        # Without TAC, do not invent a mutability from empty opcode sets.
        state = hint if hint in VALID_MUTABILITY else ("payable" if is_receive else None)
        return {
            "state_mutability": state,
            "source": "hint" if state else "unknown",
            "confidence": "low",
            "evidence": sorted(set(evidence + (["hint:%s" % state] if state else ["no_tac"]))),
        }

    if is_public:
        if is_receive:
            payable = True
        elif not trace_nonzero and has_tac:
            guard = _has_callvalue_guard(_statements(func))
            if guard:
                payable = False
                evidence.append("callvalue_guard")
            else:
                payable = True
                evidence.append("no_callvalue_guard")
        if payable:
            state = "payable"
        elif writes or unknown_internal:
            state = _PUBLIC_WRITE_MUTABILITY
        elif reads:
            state = "view"
        else:
            state = "pure"
    else:
        # Internal functions cannot be payable in Solidity.  Writes make them
        # nonpayable; reads-only functions are view; constant helpers are pure.
        payable = False
        if writes or unknown_internal:
            state = "nonpayable"
        elif reads:
            state = "view"
        else:
            state = "pure"

    if state not in VALID_MUTABILITY:
        state = hint if hint in VALID_MUTABILITY else "nonpayable"

    if trace_nonzero or trace_storage:
        source = "trace+static_tac" if has_tac else "trace"
    elif has_tac:
        source = "static_tac"
    elif hint in VALID_MUTABILITY:
        source = "hint"
        evidence.append("hint:%s" % hint)
    else:
        source = "unknown"

    if not has_tac and source == "hint":
        confidence = "low"
    elif unknown_internal:
        confidence = "medium"
    elif trace_nonzero:
        confidence = "high"
    elif trace_storage:
        confidence = "medium"
    elif has_tac:
        # CALLVALUE guard alone cannot distinguish a nonpayable guard from a
        # body-level require(msg.value > 0); trace evidence upgrades it.
        confidence = "medium" if is_public and not payable else "high"
    else:
        confidence = "low"

    return {
        "state_mutability": state,
        "source": source,
        "confidence": confidence,
        "evidence": sorted(set(evidence)),
    }


def infer_all_mutabilities(functions: Sequence[Dict[str, Any]],
                           call_edges: Optional[Sequence[Dict[str, Any]]] = None,
                           traces: Optional[Sequence[Dict[str, Any]]] = None
                           ) -> Dict[str, Dict[str, Any]]:
    """Infer mutability for every function using TAC + call graph + trace hints."""
    funcs = [f for f in functions if isinstance(f, dict) and f.get("func_key")]
    by_key: Dict[str, Dict[str, Any]] = {str(f["func_key"]): f for f in funcs}
    direct_ops: Dict[str, Set[str]] = {key: set(_op_list(_statements(func)))
                                        for key, func in by_key.items()}

    callees: Dict[str, Set[str]] = defaultdict(set)
    for edge in call_edges or []:
        if not isinstance(edge, dict):
            continue
        caller = str(edge.get("caller") or "")
        callee = str(edge.get("callee") or "")
        if caller and callee:
            callees[caller].add(callee)

    writes: Dict[str, bool] = {key: bool(ops & WRITE_OPS)
                               for key, ops in direct_ops.items()}
    reads: Dict[str, bool] = {key: bool(ops & READ_OPS)
                              for key, ops in direct_ops.items()}
    unknown: Dict[str, bool] = {key: False for key in by_key}
    graph_writes: Dict[str, Set[str]] = defaultdict(set)
    graph_reads: Dict[str, Set[str]] = defaultdict(set)

    # A missing internal call edge is not proof of purity; mark it as an
    # unknown internal dependency and conservatively keep the caller non-view.
    for caller, ops in direct_ops.items():
        if "CALLPRIVATE" in ops and not callees.get(caller):
            unknown[caller] = True

    for _ in range(max(1, len(by_key) + 1)):
        changed = False
        for caller in by_key:
            for callee in callees.get(caller, set()):
                if callee not in by_key:
                    if not unknown[caller]:
                        unknown[caller] = True
                        changed = True
                    continue
                if writes.get(callee) and not writes.get(caller):
                    writes[caller] = True
                    graph_writes[caller].add(callee)
                    changed = True
                if reads.get(callee) and not reads.get(caller):
                    reads[caller] = True
                    graph_reads[caller].add(callee)
                    changed = True
        if not changed:
            break

    trace_info = _trace_evidence(funcs, traces)
    results: Dict[str, Dict[str, Any]] = {}
    for key, func in by_key.items():
        ops = direct_ops.get(key, set())
        trace = trace_info.get(key) or {}
        hint = str(func.get("state_mutability") or "").strip().lower() or None
        evidence = []
        for op in sorted(ops & WRITE_OPS):
            evidence.append("direct_write:%s" % op)
        for op in sorted(ops & READ_OPS):
            evidence.append("direct_read:%s" % op)
        for callee in sorted(graph_writes.get(key, set())):
            evidence.append("callgraph_write:%s" % callee)
        for callee in sorted(graph_reads.get(key, set())):
            evidence.append("callgraph_read:%s" % callee)
        if unknown.get(key):
            evidence.append("unresolved_internal_call")

        result = _classify(
            func,
            writes=writes.get(key, False),
            reads=reads.get(key, False),
            unknown_internal=unknown.get(key, False),
            payable=False,
            has_tac=bool(_statements(func)),
            trace_nonzero=bool(trace.get("nonzero_value")),
            trace_storage=bool(trace.get("storage_diff")),
            hint=hint,
        )
        result["evidence"] = sorted(set((result.get("evidence") or []) + evidence))
        result["func_key"] = key
        results[key] = result
    return results


def infer_mutability(func: Dict[str, Any], func_by_key: Optional[Dict[str, Dict[str, Any]]] = None,
                     call_edges: Optional[Sequence[Dict[str, Any]]] = None,
                     traces: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Convenience wrapper for one function (primarily for tests)."""
    funcs = list((func_by_key or {}).values())
    if not any(str(f.get("func_key")) == str(func.get("func_key")) for f in funcs):
        funcs.append(func)
    return infer_all_mutabilities(funcs, call_edges, traces).get(
        str(func.get("func_key")), {}
    )
