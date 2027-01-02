"""Stage: llm — 逐函数调用 LLM gateway，生成 Solidity 函数代码。"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict

from packages.core.db import Database
from packages.core.generation import normalize_generated_function, validate_generated_function
from packages.core.llm import LlmGateway, extract_code
from packages.core.prompts import SYSTEM_PROMPT, build_function_prompt
from packages.core.validation import validate_function_source

log = logging.getLogger("llm-decompile.worker.llm")

STAGE = "llm"


def callee_first_order(rows: list[Dict[str, Any]],
                       edges: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Order function rows so internal callees get frozen before callers."""
    by_key = {str(r["func_key"]): r for r in rows}
    state: Dict[str, int] = {}
    out: list[Dict[str, Any]] = []

    def visit(key: str) -> None:
        if state.get(key) == 2:
            return
        if state.get(key) == 1:
            return
        state[key] = 1
        for edge in edges:
            if str(edge.get("caller")) != key:
                continue
            callee = str(edge.get("callee"))
            if callee in by_key:
                visit(callee)
        state[key] = 2
        out.append(by_key[key])

    for row in rows:
        visit(str(row["func_key"]))
    return out


def run_llm(db: Database, settings: Any, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 60)
    db.add_event(task_id, STAGE, "info", "generating functions via LLM gateway")

    rows = db.get_function_results(task_id)
    functions_by_key = {f["func_key"]: f for f in db.get_functions(task_id)}
    edges = db.get_call_edges(task_id)
    traces = db.get_traces(task_id)
    ordered_rows = callee_first_order(rows, edges)
    gateway = LlmGateway(settings)
    total = len(ordered_rows)
    done = 0
    failed = 0

    for i, row in enumerate(ordered_rows):
        func_key = row["func_key"]
        func = functions_by_key.get(func_key) or {}
        # Rebuild just-in-time: callees generated earlier in topological order
        # have frozen headers, so callers receive their complete signatures.
        prompt = (build_function_prompt(func, edges, functions_by_key, traces)
                  if func else (row.get("prompt") or ""))
        if not prompt:
            continue
        existing = (row.get("source") or "").strip()
        if existing and not row.get("error"):
            template_matches: list[Dict[str, Any]] = []
            norm, header, norm_errors = normalize_generated_function(
                existing, func, template_matches=template_matches
            )
            existing_errors = list(norm_errors)
            existing_errors.extend(validate_function_source(norm))
            existing_errors.extend(validate_generated_function(norm, func))
            if not existing_errors:
                if norm.strip() != existing:
                    db.save_function_source(task_id, func_key, norm)
                if header:
                    db.update_function_header(task_id, func_key, header)
                    func["frozen_header"] = header
                    functions_by_key[func_key] = func
                for match in template_matches:
                    db.add_event(task_id, STAGE, "info",
                                 "reused vendored template: %s" % match.get("template_id"),
                                 {"func_key": func_key, **match})
                # Checkpoint/resume: keep functions that are already valid.
                done += 1
                db.update_stage(task_id, STAGE, 60 + int(20 * (i + 1) / max(1, total)))
                continue
        try:
            started = time.monotonic()
            resp = gateway.chat([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ])
            elapsed_ms = int((time.monotonic() - started) * 1000)
            choice = (resp.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            finish_reason = choice.get("finish_reason")
            raw_code = extract_code(message.get("content") or "")
            template_matches = []
            norm_code, header, norm_errors = normalize_generated_function(
                raw_code, func, template_matches=template_matches
            )
            usage = resp.get("usage") or {}
            model = resp.get("model") or getattr(settings, "llm_model", "")
            validation_errors: list[str] = []
            if finish_reason == "length":
                validation_errors.append("LLM response truncated (finish_reason=length)")
            validation_errors.extend(norm_errors)
            validation_errors.extend(validate_function_source(norm_code))
            validation_errors.extend(validate_generated_function(norm_code, func))
            for match in template_matches:
                db.add_event(task_id, STAGE, "info",
                             "vendored template applied: %s" % match.get("template_id"),
                             {"func_key": func_key, **match})
            if validation_errors:
                failed += 1
                message_text = "; ".join(validation_errors)[:500]
                db.save_function_source(
                    task_id, func_key, "", compiled=None, repairs=0, model=model,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    error=message_text,
                )
                db.add_event(task_id, STAGE, "warn",
                             "llm invalid output %s: %s" % (func_key, message_text))
            else:
                db.save_function_source(
                    task_id, func_key, norm_code, compiled=None, repairs=0, model=model,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    error=None,
                )
                if header:
                    db.update_function_header(task_id, func_key, header)
                    func["frozen_header"] = header
                    functions_by_key[func_key] = func
                db.add_event(
                    task_id, STAGE, "info",
                    "llm generated %s" % func_key,
                    {"func_key": func_key, "signature": header,
                     "state_mutability": func.get("state_mutability"),
                     "mutability_source": func.get("mutability_source"),
                     "mutability_confidence": func.get("mutability_confidence"),
                     "prompt_chars": len(prompt),
                     "prompt_tokens": usage.get("prompt_tokens"),
                     "completion_tokens": usage.get("completion_tokens"),
                     "duration_ms": elapsed_ms, "finish_reason": finish_reason},
                )
                done += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            db.save_function_source(task_id, func_key, "", error=str(exc)[:500])
            db.add_event(task_id, STAGE, "error", "llm failed %s: %s" % (func_key, exc))

        db.update_stage(task_id, STAGE, 60 + int(20 * (i + 1) / max(1, total)))

    # Rebuild prompts now that internal/helper headers are frozen.  Later
    # aggregate and validate repairs therefore see full callee signatures.
    refreshed = db.get_functions(task_id)
    by_key = {f["func_key"]: f for f in refreshed}
    for row in db.get_function_results(task_id):
        f = by_key.get(row["func_key"])
        if not f:
            continue
        db.save_function_prompt(
            task_id, row["func_key"], f.get("selector"), f.get("name"),
            build_function_prompt(f, edges, by_key, traces),
        )

    db.set_checkpoint(task_id, STAGE, 80)
    db.add_event(task_id, STAGE, "info",
                 "llm: %d/%d functions generated" % (done, total),
                 {"generated": done, "failed": failed, "total": total})
    log.info("task %s: llm %d/%d generated", task_id, done, total)
    return {"generated": done, "total": total}
