"""Response shaping for the public API."""
from __future__ import annotations

from typing import Any, Dict, Optional


def build_task_response(task: Dict[str, Any],
                        result: Optional[Dict[str, Any]] = None,
                        bytecode: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    status = task.get("status")
    body: Dict[str, Any] = {
        "task_id": str(task["id"]),
        "chain_id": task["chain_id"],
        "address": task["address"],
    }

    if status in ("queued", "running"):
        body.update({
            "status": "pending",
            "stage": task.get("stage") or "queued",
            "progress": task.get("progress") or 0,
        })
        return body

    if status == "failed":
        body.update({
            "status": "failed",
            "error": task.get("error") or {"message": "unknown error"},
        })
        return body

    # done
    confidence = None
    if result and result.get("confidence") is not None:
        confidence = float(result["confidence"])

    body.update({
        "status": "done",
        "stage": task.get("stage"),
        "progress": task.get("progress") or 100,
        "code_hash": task.get("code_hash"),
        "bytecode_size": (bytecode or {}).get("size"),
        "contract_name": (result or {}).get("contract_name"),
        "source": (result or {}).get("source"),
        "compiled": bool((result or {}).get("compiled", False)),
        "confidence": confidence,
        "validation": (result or {}).get("validation"),
    })
    return body
