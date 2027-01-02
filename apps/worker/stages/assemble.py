"""Stage: assemble — 为每个函数组装 prompt（TAC + 调用关系 + 链上具体值）。"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from packages.core.db import Database
from packages.core.prompts import build_function_prompt, function_label

log = logging.getLogger("llm-decompile.worker.assemble")

STAGE = "assemble"


def _has_tac(func: Dict[str, Any]) -> bool:
    tac = func.get("tac")
    if isinstance(tac, str):
        try:
            tac = json.loads(tac)
        except ValueError:
            return False
    return bool(tac)


def eligible_functions(functions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for f in functions:
        name = (f.get("name") or "").strip()
        if name == "__function_selector__":
            continue
        if not _has_tac(f):
            continue
        out.append(f)
    return out


def run_assemble(db: Database, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 50)
    db.add_event(task_id, STAGE, "info", "assembling function prompts")

    functions = db.get_functions(task_id)
    edges = db.get_call_edges(task_id)
    traces = db.get_traces(task_id)

    func_by_key = {f["func_key"]: f for f in functions}
    targets = eligible_functions(functions)

    db.clear_function_results(task_id)
    for func in targets:
        prompt = build_function_prompt(func, edges, func_by_key, traces)
        db.save_function_prompt(task_id, func["func_key"], func.get("selector"),
                                func.get("name"), prompt)

    db.set_checkpoint(task_id, STAGE, 60)
    db.update_stage(task_id, STAGE, 60)
    db.add_event(task_id, STAGE, "info", "assemble: %d prompts" % len(targets),
                 {"prompts": len(targets),
                  "functions_with_event_logs": sum(
                      1 for f in targets if f.get("event_logs")),
                  "functions_with_frozen_header": sum(
                      1 for f in targets if f.get("frozen_header")),
                  "call_edges": len(edges),
                  "traces": len(traces)})
    log.info("task %s: assemble %d prompts", task_id, len(targets))
    return {"prompts": len(targets)}
