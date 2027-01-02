"""M2 prompt 构造：签名 + TAC + 内部调用关系 + 链上具体值。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from packages.core.dispatch import function_signature

SYSTEM_PROMPT = """你是 Solidity 反编译专家。输入是一个 EVM 函数的 Gigahorse TAC、函数签名、内部调用关系、事件日志和链上历史交易中观察到的具体值。请把它翻译成一个等价的 Solidity 函数。

严格要求：
1. 只输出一个 Solidity 函数定义（function 签名 + 函数体）。不要输出 pragma / contract / import / 状态变量声明，也不要输出解释文字。
2. 存储读写必须使用合约中已提供的辅助函数：
   - _sload(uint256 slot) internal view returns (uint256)
   - _sstore(uint256 slot, uint256 value) internal
   - _tload(uint256 slot) internal view returns (uint256)
   - _tstore(uint256 slot, uint256 value) internal
   例如 TAC 里的 `SLOAD 0x0 -> v` 写成 `uint256 v = _sload(0x0);`；TLOAD/TSTORE 使用 `_tload/_tstore`。
3. 必须恢复「事件日志」中出现的每个 LOG0..LOG4。聚合层会根据 TAC 的 EventSignatureInContract 自动生成 event 声明；优先写 `emit`，事件名无法解析时写 `assembly { logN(...) }`。禁止省略日志，也不能只写注释。
4. 外部调用用 `address.call(...)` / `address.staticcall(...)`。
5. 调用本合约其他函数时，必须使用「内部调用关系」中的完整函数签名；参数顺序和类型不可改变。没有名字的内部函数使用给出的占位名。
6. 函数签名只能使用合法 Solidity 关键字：
   - 可见性：public | external | internal | private（三选一，不能重复）
   - 状态修饰：payable | view | pure（可选，不能写 nonpayable）
   - 严禁把 nonpayable 当作函数关键字
   - 禁止使用 ABI 字段名 nonpayable；它只出现在 ABI JSON 中，不是 Solidity 关键字
7. 函数名、参数类型、返回类型和状态修饰必须严格沿用目标函数元数据，不要自行猜测或改名；目标 mutability=nonpayable 时，Solidity 函数头中省略该关键字，不要写 payable。
   - 目标函数名为 `func_0x...` 时，保留这个占位名；聚合层会用 fallback selector dispatcher 保留原始 selector。
   - 不要为了改变 selector 而改函数名或参数类型。
8. 权限检查中，role registry 的 `staticcall` 返回成功表示调用者已授权。必须使用 `if (!ok) revert(...)`，绝不能写成 `if (ok) revert(...)`。
9. transient reentrancy guard 在主网必须使用 `_tload/_tstore`，并在退出时执行 `_tstore(guardSlot, 0)`；不要反转 `block.chainid` 分支。
10. 输出必须是单个完整、可被 solc 编译的函数定义，使用 ```solidity ... ``` 代码块包裹。"""


def function_label(func: Dict[str, Any]) -> str:
    """函数显示名：有名用名字，无名用 func_<key>。"""
    name = (func.get("name") or "").strip()
    key = func.get("func_key") or "?"
    if name and "(" in name and ")" in name and not name.startswith("0x"):
        return name
    return "func_%s" % key


def _label_of_key(key: str, func_by_key: Dict[str, Dict[str, Any]]) -> str:
    f = func_by_key.get(key)
    return function_label(f) if f else "func_%s" % key


def _event_logs(func: Dict[str, Any]) -> List[Dict[str, Any]]:
    value = func.get("event_logs") or []
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _render_trace(trace: Dict[str, Any], max_storage: int = 8, max_calls: int = 8) -> List[str]:
    summary = trace.get("summary") or {}
    lines = ["[交易 %s block %s]" % (trace.get("tx_hash"), trace.get("block_number"))]
    storage = summary.get("storage") or []
    if storage:
        lines.append("  storage:")
        for rec in storage[:max_storage]:
            orig = ", ".join((rec.get("original") or [])[:2]) or "-"
            dirty = ", ".join((rec.get("dirty") or [])[:2]) or "-"
            lines.append("    slot %s: original=%s dirty=%s" % (rec.get("slot"), orig, dirty))
    calls = summary.get("calls") or []
    if calls:
        lines.append("  calls:")
        seen = set()
        n = 0
        for c in calls:
            line = "    %s -> %s selector=%s" % (c.get("call_type"), c.get("to"), c.get("selector"))
            if line in seen:
                continue
            seen.add(line)
            lines.append(line)
            n += 1
            if n >= max_calls:
                break
    return lines


def build_function_prompt(func: Dict[str, Any],
                          call_edges: List[Dict[str, Any]],
                          func_by_key: Dict[str, Dict[str, Any]],
                          traces: List[Dict[str, Any]],
                          max_traces: int = 3) -> str:
    key = func.get("func_key")
    selector = (func.get("selector") or "").lower() or None
    label = function_label(func)
    visibility = "public" if func.get("is_public") else "internal"

    head = "目标函数: %s  (%s)" % (label, visibility)
    if selector:
        head += "  selector=%s" % selector
    param_types = [str(x) for x in (func.get("param_types") or []) if x]
    if param_types:
        head += "  参数原型=(%s)" % ",".join(param_types)
    mutability = str(func.get("state_mutability") or "").strip().lower()
    if mutability == "nonpayable":
        head += "  mutability=nonpayable (ABI 值；Solidity 函数头不要写 nonpayable 或 payable)"
    elif mutability in ("payable", "view", "pure"):
        head += "  mutability=%s" % mutability
    # NOTE: Heimdall output/mutability inference is heuristic on unverified
    # bytecode (it can say pure for a function that reads state).  Do not feed
    # those unreliable fields to the LLM as authoritative signature facts.
    frozen_header = str(func.get("frozen_header") or "").strip()
    if frozen_header:
        head += "\n固定签名: %s" % frozen_header
    name_status = str(func.get("name_status") or "").lower()
    if name_status in ("ambiguous", "unresolved"):
        head += "  名称状态=%s" % name_status
    if label == "fallback()":
        head += "  [fallback 函数：请输出 `fallback() external ...` 形式，不要写 `function fallback()`]"

    lines: List[str] = [head, "", "[TAC]", (func.get("tac_text") or "").rstrip(), ""]

    out_edges = [e for e in call_edges if e.get("caller") == key]
    in_edges = [e for e in call_edges if e.get("callee") == key]

    lines.append("[内部调用关系]")
    if out_edges:
        callees = []
        seen = set()
        for e in out_edges:
            callee = e["callee"]
            if callee in seen:
                continue
            seen.add(callee)
            cf = func_by_key.get(callee)
            signature = function_signature(cf) if cf else "func_%s" % callee
            callees.append("%s (%s)" % (signature, callee))
        lines.append("- 本函数调用: " + "; ".join(callees))
    else:
        lines.append("- 本函数调用: 无")
    if in_edges:
        callers = sorted({function_signature(func_by_key[e["caller"]])
                          if e["caller"] in func_by_key else "func_%s" % e["caller"]
                          for e in in_edges})
        lines.append("- 被调用 (调用者): " + "; ".join(callers))
    else:
        lines.append("- 被调用 (调用者): 无")

    logs = _event_logs(func)
    if logs:
        lines.append("")
        lines.append("[事件日志]")
        for log in logs:
            uses = []
            for u in (log.get("uses") or []):
                var = u.get("var") or "?"
                value = u.get("value")
                uses.append("%s=%s" % (var, value) if value else str(var))
            signature = log.get("signature")
            suffix = " (%s)" % signature if signature else ""
            lines.append("  %s %s%s" % (log.get("op") or "LOG?", ", ".join(uses), suffix))

    lines.append("")
    lines.append("[链上具体值]")
    if selector:
        rel = [t for t in traces if (t.get("selector") or "").lower() == selector]
    else:
        rel = list(traces)
    if not rel:
        lines.append("（无）")
    else:
        for t in rel[:max_traces]:
            lines.extend(_render_trace(t))

    return "\n".join(lines).rstrip() + "\n"
