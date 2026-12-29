"""Stage: llm — 逐函数调用 LLM gateway，生成 Solidity 函数代码。"""
from __future__ import annotations

import logging
from typing import Any, Dict

from packages.core.db import Database
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT
from packages.core.validation import validate_function_source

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
    failed = 0

    for i, row in enumerate(rows):
        func_key = row["func_key"]
        prompt = row.get("prompt") or ""
        if not prompt:
            continue
        existing = (row.get("source") or "").strip()
        if existing and not row.get("error") and not validate_function_source(existing):
            # Checkpoint/resume: keep functions that are already valid.
            done += 1
            db.update_stage(task_id, STAGE, 60 + int(20 * (i + 1) / max(1, total)))
            continue
        try:
            resp = gateway.chat([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ])
            choice = (resp.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            finish_reason = choice.get("finish_reason")
            code = extract_code(message.get("content") or "")
            usage = resp.get("usage") or {}
            model = resp.get("model") or getattr(settings, "llm_model", "")
            validation_errors: list[str] = []
            if finish_reason == "length":
                validation_errors.append("LLM response truncated (finish_reason=length)")
            validation_errors.extend(validate_function_source(code))
            if validation_errors:
                failed += 1
                message_text = "; ".join(validation_errors)[:500]
                db.save_function_source(
                    task_id, func_key, None, compiled=None, repairs=0, model=model,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    error=message_text,
                )
                db.add_event(task_id, STAGE, "warn",
                             "llm invalid output %s: %s" % (func_key, message_text))
            else:
                db.save_function_source(
                    task_id, func_key, code, compiled=None, repairs=0, model=model,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    error=None,
                )
                done += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            db.save_function_source(task_id, func_key, None, error=str(exc)[:500])
            db.add_event(task_id, STAGE, "error", "llm failed %s: %s" % (func_key, exc))

        db.update_stage(task_id, STAGE, 60 + int(20 * (i + 1) / max(1, total)))

    db.set_checkpoint(task_id, STAGE, 80)
    db.add_event(task_id, STAGE, "info",
                 "llm: %d/%d functions generated" % (done, total),
                 {"generated": done, "failed": failed, "total": total})
    log.info("task %s: llm %d/%d generated", task_id, done, total)
    return {"generated": done, "total": total}
