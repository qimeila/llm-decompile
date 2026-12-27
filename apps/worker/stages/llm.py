"""Stage: llm — 逐函数调用 LLM gateway，生成 Solidity 函数代码。"""
from __future__ import annotations

import logging
from typing import Any, Dict

from packages.core.db import Database
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT

log = logging.getLogger("llm-decompile.worker.llm")

STAGE = "llm"


def run_llm(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 60)
    db.add_event(task_id, STAGE, "info", "generating functions via LLM gateway")

    rows = db.get_function_results(task_id)
    gateway = LlmGateway(settings)
    total = len(rows)
    done = 0

    for i, row in enumerate(rows):
        func_key = row["func_key"]
        prompt = row.get("prompt") or ""
        if not prompt:
            continue
        try:
            resp = gateway.chat([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ])
            message = ((resp.get("choices") or [{}])[0].get("message") or {})
            code = extract_code(message.get("content") or "")
            usage = resp.get("usage") or {}
            db.save_function_source(
                task_id, func_key, code, compiled=None, repairs=0,
                model=resp.get("model") or getattr(settings, "llm_model", ""),
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                error=None,
            )
            done += 1
        except Exception as exc:  # noqa: BLE001
            db.save_function_source(task_id, func_key, None, error=str(exc)[:500])
            db.add_event(task_id, STAGE, "error", "llm failed %s: %s" % (func_key, exc))

        db.update_stage(task_id, STAGE, 60 + int(20 * (i + 1) / max(1, total)))

    db.add_event(task_id, STAGE, "info",
                 "llm: %d/%d functions generated" % (done, total),
                 {"generated": done, "total": total})
    log.info("task %s: llm %d/%d generated", task_id, done, total)
    return {"generated": done, "total": total}
