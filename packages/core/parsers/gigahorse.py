"""Parse Gigahorse output CSVs (``.temp/<contract>/out/*.csv``).

主要用到的 relation（来自 logic/decompiler_output.dl）:
  HighLevelFunctionName(func, name)
  PublicFunction(func, selector)
  FunctionIsInner(func)
  IRFunctionEntry(func)
  InFunction(block, func)
  TAC_Op(stmt, op) / TAC_Use(stmt, var, i) / TAC_Def(stmt, var, n)
  TAC_Statement_Next(stmt, next)
  TAC_Block(stmt, block) / TAC_Block_Head(block, stmt) / TAC_Block_Gas(block, gas)
  TAC_Variable_Value(var, value)
  LocalBlockEdge(from, to)
  IRFunctionCall(caller_block, callee_func)
"""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from packages.core.signature_utils import normalize_topic


def _rows(path: Path, ncols: int) -> List[Tuple[str, ...]]:
    if not path.exists():
        return []
    out: List[Tuple[str, ...]] = []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.reader(fh, delimiter="\t"):
            if not row or not row[0].strip():
                continue
            out.append(tuple(c.strip() for c in row[:ncols]))
    return out


def _single(path: Path) -> List[str]:
    return [r[0] for r in _rows(path, 1) if r[0]]


def normalize_selector(value: Optional[str]) -> Optional[str]:
    """'0x60fe47b1' / '0xc55699c' -> '0x0c55699c'（统一 8 位 hex）。"""
    if not value:
        return None
    try:
        return "0x%08x" % int(value, 16)
    except ValueError:
        return None


def _hex_key(value: str) -> Tuple[int, int]:
    try:
        return (0, int(value, 16))
    except ValueError:
        return (1, 0)


def _pick_name(names: List[str]) -> Optional[str]:
    for name in names:
        if name and name not in ("__function_selector__", "()") and not name.startswith("__"):
            return name
    return names[0] if names else None


def signature_args(name: str) -> List[str]:
    """'set(uint256,(address,bool))' -> ['uint256', '(address,bool)']"""
    if "(" not in name or not name.endswith(")"):
        return []
    inner = name[name.index("(") + 1 : -1].strip()
    if not inner:
        return []
    args: List[str] = []
    depth = 0
    cur: List[str] = []
    for ch in inner:
        if ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        cur.append(ch)
    if cur:
        args.append("".join(cur).strip())
    return [a for a in args if a]


def _fmt_var(var: str, values: Dict[str, str]) -> str:
    val = values.get(var)
    return "%s=%s" % (var, val) if val else var


def _render_tac(blocks: List[Dict[str, Any]], statements: List[Dict[str, Any]],
                values: Dict[str, str]) -> str:
    by_id = {st["id"]: st for st in statements}
    lines: List[str] = []
    for blk in blocks:
        lines.append("block %s (head %s, gas %s)" % (blk["block"], blk.get("head") or "?",
                                                      blk.get("gas") or "?"))
        for sid in blk["statements"]:
            st = by_id.get(sid)
            if not st:
                continue
            line = "%s: %s" % (sid, st.get("op") or "?")
            uses = st.get("uses") or []
            defs = st.get("defs") or []
            if uses:
                line += " " + ", ".join(_fmt_var(v, values) for v in uses)
            if defs:
                line += " -> " + ", ".join(defs)
            lines.append("  " + line)
        if blk.get("edges"):
            lines.append("  -> " + ", ".join(blk["edges"]))
    return "\n".join(lines)


def parse(out_dir: Path) -> Dict[str, Any]:
    """解析 gigahorse out 目录，返回 functions / signatures / call_edges。"""
    out_dir = Path(out_dir)

    names: Dict[str, List[str]] = defaultdict(list)
    for func, name in _rows(out_dir / "HighLevelFunctionName.csv", 2):
        if name:
            names[func].append(name)

    selectors: Dict[str, str] = {}
    for func, sel in _rows(out_dir / "PublicFunction.csv", 2):
        norm = normalize_selector(sel)
        if norm:
            selectors[func] = norm

    inner = set(_single(out_dir / "FunctionIsInner.csv"))
    entries = _single(out_dir / "IRFunctionEntry.csv") or _single(out_dir / "Function.csv")

    op: Dict[str, str] = {s: o for s, o in _rows(out_dir / "TAC_Op.csv", 2)}
    stmt_ids = _single(out_dir / "TAC_Stmt.csv")
    block_of: Dict[str, str] = {s: b for s, b in _rows(out_dir / "TAC_Block.csv", 2)}
    in_function: Dict[str, str] = {b: f for b, f in _rows(out_dir / "InFunction.csv", 2)}

    uses: Dict[str, List[Tuple[int, str]]] = defaultdict(list)
    for stmt, var, idx in _rows(out_dir / "TAC_Use.csv", 3):
        try:
            i = int(idx)
        except ValueError:
            i = 0
        uses[stmt].append((i, var))

    defs: Dict[str, List[Tuple[int, str]]] = defaultdict(list)
    for stmt, var, idx in _rows(out_dir / "TAC_Def.csv", 3):
        try:
            i = int(idx)
        except ValueError:
            i = 0
        defs[stmt].append((i, var))

    nxt: Dict[str, List[str]] = defaultdict(list)
    for stmt, n in _rows(out_dir / "TAC_Statement_Next.csv", 2):
        nxt[stmt].append(n)

    values: Dict[str, str] = {v: val for v, val in _rows(out_dir / "TAC_Variable_Value.csv", 2)}
    event_signatures = {}
    for topic, name in _rows(out_dir / "EventSignatureInContract.csv", 2):
        norm = normalize_topic(topic)
        if norm and name:
            event_signatures[norm] = name
    block_heads: Dict[str, str] = {b: s for b, s in _rows(out_dir / "TAC_Block_Head.csv", 2)}
    block_gas: Dict[str, str] = {b: g for b, g in _rows(out_dir / "TAC_Block_Gas.csv", 2)}

    block_edges: Dict[str, List[str]] = defaultdict(list)
    for a, b in _rows(out_dir / "LocalBlockEdge.csv", 2):
        block_edges[a].append(b)

    # 语句 -> 函数（stmt -> block -> func）
    func_stmts: Dict[str, List[str]] = defaultdict(list)
    for stmt in stmt_ids or list(op.keys()):
        blk = block_of.get(stmt)
        fn = in_function.get(blk) if blk else None
        if fn is not None:
            func_stmts[fn].append(stmt)

    func_keys = list(dict.fromkeys(entries + list(names.keys()) + list(func_stmts.keys())))

    functions: List[Dict[str, Any]] = []
    for fn in func_keys:
        stmts = sorted(set(func_stmts.get(fn, [])), key=_hex_key)
        statements = []
        event_logs = []
        for stmt in stmts:
            statements.append({
                "id": stmt,
                "block": block_of.get(stmt),
                "op": op.get(stmt),
                "uses": [v for _, v in sorted(uses.get(stmt, []))],
                "defs": [v for _, v in sorted(defs.get(stmt, []))],
                "next": sorted(nxt.get(stmt, []), key=_hex_key),
            })
            op_name = (op.get(stmt) or "").upper()
            if op_name in ("LOG0", "LOG1", "LOG2", "LOG3", "LOG4"):
                use_rows = [
                    {"index": i, "var": v, "value": values.get(v)}
                    for i, v in sorted(uses.get(stmt, []))
                ]
                raw_topic0 = next(
                    (u.get("value") for u in use_rows if u.get("index") == 2), None
                )
                topic0 = normalize_topic(raw_topic0)
                signature = event_signatures.get(topic0) if topic0 else None
                event_logs.append({
                    "stmt": stmt,
                    "op": op_name,
                    "topic0": topic0,
                    "topics": [
                        normalize_topic(u.get("value"))
                        for u in use_rows
                        if int(u.get("index") or 0) >= 2 and u.get("value")
                    ],
                    "signature": signature,
                    "signature_source": "gigahorse" if signature else None,
                    "signature_status": "resolved" if signature else "unresolved",
                    "uses": use_rows,
                })

        seen_blocks = list(dict.fromkeys(
            block_of.get(stmt) for stmt in stmts if block_of.get(stmt)))
        blocks = []
        for blk in seen_blocks:
            blocks.append({
                "block": blk,
                "head": block_heads.get(blk),
                "gas": block_gas.get(blk),
                "statements": [st["id"] for st in statements if st["block"] == blk],
                "edges": block_edges.get(blk, []),
            })

        functions.append({
            "func_key": fn,
            "name": _pick_name(names.get(fn, [])),
            "names": names.get(fn, []),
            "selector": selectors.get(fn),
            "is_public": fn in selectors,
            "is_inner": fn in inner,
            "statements": statements,
            "blocks": blocks,
            "event_logs": event_logs,
            "tac_text": _render_tac(blocks, statements, values),
        })

    signatures: List[Dict[str, Any]] = []
    for fn in func_keys:
        selector = selectors.get(fn)
        name = _pick_name(names.get(fn, []))
        if not selector or not name:
            continue
        signatures.append({
            "selector": selector,
            "signature": name,
            "args": signature_args(name),
        })

    call_edges: List[Dict[str, str]] = []
    seen_edges = set()
    for caller_block, callee in _rows(out_dir / "IRFunctionCall.csv", 2):
        caller = in_function.get(caller_block, "unknown")
        key = (caller, callee, caller_block)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        call_edges.append({"caller": caller, "callee": callee, "block": caller_block})

    return {
        "functions": functions,
        "signatures": signatures,
        "call_edges": call_edges,
    }
