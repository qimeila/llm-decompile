"""Parse Heimdall decompile ABI output.

`heimdall decompile <hex> --skip-resolving -o <dir> -n contract`
会写出 `contract-abi.json`。未解析的函数名形如 `Unresolved_60fe47b1`，
从中可拿到 selector；inputs 给出参数类型原型。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from packages.core.parsers.gigahorse import normalize_selector
from packages.core.signature_utils import abi_type_from_abi_item, selector_from_signature


def parse_abi(path: Path) -> List[Dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or item.get("type") != "function":
            continue
        name = item.get("name") or ""
        args = [abi_type_from_abi_item(i) for i in (item.get("inputs") or [])
                if i.get("type")]
        outputs = [abi_type_from_abi_item(i) for i in (item.get("outputs") or [])
                   if i.get("type")]
        selector = None
        signature = None
        if name.startswith("Unresolved_"):
            selector = normalize_selector(name.split("_", 1)[1])
        else:
            signature = name + "(" + ",".join(args) + ")"
            selector = selector_from_signature(signature)
        out.append({
            "selector": selector,
            "signature": signature,
            "args": args,
            "outputs": outputs,
            "state_mutability": item.get("stateMutability"),
        })
    return out
