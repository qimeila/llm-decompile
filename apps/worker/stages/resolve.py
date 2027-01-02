"""Stage: resolve selector -> ABI signature/name.

The target bytecode is normally unverified.  We therefore do not query
Etherscan/Sourcify source; candidates come from the public signature database
and are accepted only after the selector hash is verified.  Unresolved and
ambiguous selectors remain explicit and are routed through the fallback
dispatcher during aggregation.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from packages.core.db import Database
from packages.core.signature_resolver import lookup_openchain, resolve_function_name
from packages.core.signature_utils import parse_signature, selector_from_signature

log = logging.getLogger("llm-decompile.worker.resolve")

STAGE = "resolve"


def _valid_gigahorse_name(func: Dict[str, Any]) -> bool:
    name = str(func.get("name") or "").strip()
    sel = str(func.get("selector") or "").lower()
    return bool(parse_signature(name) and sel and selector_from_signature(name) == sel)


def run_resolve(db: Database, task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 52)
    db.add_event(task_id, STAGE, "info", "resolving selectors to ABI signatures")

    functions = db.get_functions(task_id)
    sig_rows = db.get_signatures(task_id)

    heimdall: Dict[str, Dict[str, Any]] = {}
    gigahorse: Dict[str, Dict[str, Any]] = {}
    for row in sig_rows:
        sel = str(row.get("selector") or "").lower()
        if not sel:
            continue
        if row.get("source") == "heimdall":
            heimdall[sel] = row
        elif row.get("source") == "gigahorse":
            gigahorse[sel] = row

    public = [
        f for f in functions
        if f.get("is_public") and str(f.get("selector") or "").lower()
        and str(f.get("selector") or "").lower() != "0x00000000"
    ]
    need_lookup = [
        str(f["selector"]).lower() for f in public
        if not _valid_gigahorse_name(f)
    ]
    lookup = lookup_openchain(need_lookup) if need_lookup else {}

    resolved = ambiguous = unresolved = 0
    resolution_details: List[Dict[str, Any]] = []
    for func in public:
        sel = str(func.get("selector") or "").lower()
        hrow = heimdall.get(sel) or {}
        grow = gigahorse.get(sel) or {}
        hargs = list(hrow.get("args") or [])
        gargs = list(grow.get("args") or [])
        houtputs = list(hrow.get("outputs") or [])
        candidates = lookup.get(sel) or []
        result = resolve_function_name(func, candidates, heimdall_args=hargs or None)

        status = result.get("status") or "unresolved"
        signature = result.get("signature")
        args = list(result.get("args") or [])
        if not args:
            # Heimdall is allowed to be incomplete, so this is only a prompt
            # hint for unresolved functions.
            args = hargs or gargs
        state_mutability = hrow.get("state_mutability") or func.get("state_mutability")

        # Keep the raw selector as an explicit marker for unresolved/ambiguous
        # functions.  function_label() turns it into func_<func_key> in prompts.
        name = signature if status == "resolved" else sel
        db.update_function_resolution(
            task_id,
            func["func_key"],
            name=name,
            name_status=status,
            name_source=result.get("source"),
            name_candidates=result.get("candidates") or [],
            param_types=args,
            state_mutability=state_mutability,
            output_types=houtputs,
        )
        if status == "resolved":
            resolved += 1
        elif status == "ambiguous":
            ambiguous += 1
        else:
            unresolved += 1
        resolution_details.append({
            "func_key": func.get("func_key"),
            "selector": sel,
            "status": status,
            "signature": signature,
            "source": result.get("source"),
            "candidate_count": len(result.get("candidates") or []),
            "param_types": args,
            "output_types": houtputs,
            "state_mutability_hint": state_mutability,
        })

    db.set_checkpoint(task_id, STAGE, 55)
    db.update_stage(task_id, STAGE, 55)
    db.add_event(task_id, STAGE, "info",
                 "resolve: %d resolved, %d ambiguous, %d unresolved" % (
                     resolved, ambiguous, unresolved),
                 {"resolved": resolved, "ambiguous": ambiguous, "unresolved": unresolved,
                  "details": resolution_details})
    log.info("task %s: resolve %d/%d resolved (%d ambiguous, %d unresolved)",
             task_id, resolved, len(public), ambiguous, unresolved)
    return {"resolved": resolved, "ambiguous": ambiguous, "unresolved": unresolved,
            "total": len(public)}
