"""solc (standard-json) 编译封装。"""
from __future__ import annotations

import json
import subprocess
from typing import Any, Dict, List, Optional

SOLC_BIN = "solc"  # solc-select shim（/usr/local/bin/solc）


def compile_source(source: str, filename: str = "Decompiled.sol",
                   timeout: int = 180, contract_name: Optional[str] = None) -> Dict[str, Any]:
    """编译 Solidity 源码，返回 {ok, errors, abi, bytecode}。"""
    payload = {
        "language": "Solidity",
        "sources": {filename: {"content": source}},
        "settings": {
            "outputSelection": {"*": {"*": ["abi", "evm.bytecode.object", "evm.deployedBytecode.object"]}},
        },
    }
    try:
        proc = subprocess.run(
            [SOLC_BIN, "--standard-json"],
            input=json.dumps(payload),
            capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        return {"ok": False, "errors": [{"message": "solc not found"}], "abi": None, "bytecode": None}
    except subprocess.TimeoutExpired:
        return {"ok": False, "errors": [{"message": "solc timeout"}], "abi": None, "bytecode": None}

    try:
        out = json.loads(proc.stdout)
    except Exception:
        msg = (proc.stderr or proc.stdout or "")[:500]
        return {"ok": False, "errors": [{"message": "solc output parse error: %s" % msg}],
                "abi": None, "bytecode": None}

    errors: List[Dict[str, Any]] = []
    for err in out.get("errors") or []:
        if err.get("severity") != "error":
            continue
        loc = err.get("sourceLocation") or {}
        errors.append({
            "message": err.get("message"),
            "formatted": err.get("formattedMessage"),
            "start": loc.get("start"),
            "end": loc.get("end"),
        })

    abi: Optional[Any] = None
    bytecode: Optional[str] = None
    deployed: Optional[str] = None
    selected = contract_name is None
    for _fname, contracts in (out.get("contracts") or {}).items():
        for cname, c in contracts.items():
            if contract_name is not None and cname != contract_name:
                continue
            abi = c.get("abi")
            evm = c.get("evm") or {}
            bytecode = (evm.get("bytecode") or {}).get("object")
            deployed = (evm.get("deployedBytecode") or {}).get("object")
            selected = True
            break
        if selected:
            break
    if contract_name is not None and not selected:
        errors.append({"message": "contract %s not found in solc output" % contract_name})

    return {"ok": not errors, "errors": errors, "abi": abi,
            "bytecode": bytecode, "deployed_bytecode": deployed}
