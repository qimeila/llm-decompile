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
from packages.core.event_resolver import choose_event_signature, lookup_openchain_events
from packages.core.mutability import infer_all_mutabilities
from packages.core.signature_resolver import lookup_openchain, resolve_function_name
from packages.core.signature_utils import normalize_topic, parse_signature, selector_from_signature

log = logging.getLogger("llm-decompile.worker.resolve")

STAGE = "resolve"


def _valid_gigahorse_name(func: Dict[str, Any]) -> bool:
    name = str(func.get("name") or "").strip()
    sel = str(func.get("selector") or "").lower()
    return bool(parse_signature(name) and sel and selector_from_signature(name) == sel)


def _event_topic0(log: Dict[str, Any]) -> Optional[str]:
    """Return the normalised topic0 from an event log record."""
    topic = log.get("topic0")
    if not topic:
        for use in log.get("uses") or []:
            try:
                index = int(use.get("index") or 0)
            except (TypeError, ValueError):
                index = 0
            if index == 2 and use.get("value"):
                topic = use.get("value")
                break
    return normalize_topic(topic)


def _infer_and_store_mutability(db: Database, task_id: str) -> Dict[str, Any]:
    """Infer mutability from TAC/call graph/trace evidence and persist it.

    This deliberately overwrites the Heimdall hint stored by the selector
    resolution loop.  The old value is kept in the log for comparison.
    """
    functions = db.get_functions(task_id)
    edges = db.get_call_edges(task_id)
    traces = db.get_traces(task_id)
    inferred = infer_all_mutabilities(functions, edges, traces)

    counts: Dict[str, int] = {}
    details: List[Dict[str, Any]] = []
    for func in functions:
        key = str(func.get("func_key"))
        result = inferred.get(key) or {}
        new_mut = result.get("state_mutability") or func.get("state_mutability")
        source = result.get("source")
        confidence = result.get("confidence")
        evidence = result.get("evidence") or []
        db.update_function_mutability(
            task_id, key, new_mut, source, confidence, evidence
        )
        label = str(new_mut or "unknown")
        counts[label] = counts.get(label, 0) + 1
        details.append({
            "func_key": key,
            "name": func.get("name"),
            "selector": func.get("selector"),
            "is_public": bool(func.get("is_public")),
            "previous": func.get("state_mutability"),
            "state_mutability": new_mut,
            "source": source,
            "confidence": confidence,
            "evidence": evidence,
        })

    db.add_event(
        task_id, STAGE, "info",
        "mutability inference: %s" % ", ".join(
            "%s=%d" % (k, counts[k]) for k in sorted(counts)
        ),
        {"counts": counts, "details": details},
    )
    log.info("task %s: mutability inference %s", task_id, counts)
    return {"counts": counts, "details": details}


def _resolve_event_topics(db: Database, task_id: str) -> Dict[str, Any]:
    """Resolve unknown LOGn topic0 values through OpenChain + keccak check."""
    functions = db.get_functions(task_id)
    unresolved_topics: List[str] = []
    for func in functions:
        logs = func.get("event_logs") or []
        if isinstance(logs, str):
            import json
            try:
                logs = json.loads(logs)
            except ValueError:
                logs = []
        for event_log in logs if isinstance(logs, list) else []:
            topic0 = _event_topic0(event_log)
            if topic0:
                event_log["topic0"] = topic0
            if not event_log.get("signature") and topic0:
                unresolved_topics.append(topic0)

    lookup = lookup_openchain_events(sorted(set(unresolved_topics))) if unresolved_topics else {}

    counts = {"total": 0, "gigahorse": 0, "openchain": 0,
              "ambiguous": 0, "unresolved": 0, "anonymous": 0}
    details: List[Dict[str, Any]] = []
    changed: List[tuple] = []

    for func in functions:
        logs = func.get("event_logs") or []
        if isinstance(logs, str):
            import json
            try:
                logs = json.loads(logs)
            except ValueError:
                logs = []
        if not isinstance(logs, list):
            continue
        func_changed = False
        for event_log in logs:
            if not isinstance(event_log, dict):
                continue
            counts["total"] += 1
            op = str(event_log.get("op") or "").upper()
            topic0 = _event_topic0(event_log)
            if topic0 and event_log.get("topic0") != topic0:
                event_log["topic0"] = topic0
                func_changed = True
            signature = str(event_log.get("signature") or "").strip() or None
            if signature:
                if not event_log.get("signature_source"):
                    event_log["signature_source"] = "gigahorse"
                    func_changed = True
                if event_log.get("signature_status") != "resolved":
                    event_log["signature_status"] = "resolved"
                    func_changed = True
                counts["gigahorse"] += 1
                details.append({
                    "func_key": func.get("func_key"), "op": op, "topic0": topic0,
                    "status": "resolved", "source": event_log.get("signature_source"),
                    "signature": signature,
                })
                continue

            if op == "LOG0" or not topic0:
                event_log["signature_status"] = "anonymous" if op == "LOG0" else "unresolved"
                event_log["signature_source"] = None
                counts["anonymous" if op == "LOG0" else "unresolved"] += 1
                details.append({
                    "func_key": func.get("func_key"), "op": op, "topic0": topic0,
                    "status": event_log["signature_status"], "signature": None,
                })
                func_changed = True
                continue

            candidates = lookup.get(topic0) or []
            topic_count = int(op[-1]) if op.startswith("LOG") and op[-1].isdigit() else 0
            result = choose_event_signature(topic0, candidates, topic_count=topic_count)
            status = result.get("status") or "unresolved"
            event_log["signature_status"] = status
            event_log["signature_source"] = result.get("source") if candidates else None
            event_log["signature_candidates"] = [
                c.get("signature") for c in (result.get("candidates") or [])
                if c.get("signature")
            ]
            if status == "resolved":
                event_log["signature"] = result.get("signature")
                counts["openchain"] += 1
            else:
                event_log["signature"] = None
                counts[status if status in counts else "unresolved"] += 1
            func_changed = True
            details.append({
                "func_key": func.get("func_key"), "op": op, "topic0": topic0,
                "status": status, "source": event_log.get("signature_source"),
                "signature": event_log.get("signature"),
                "candidate_count": len(result.get("candidates") or []),
            })

        if func_changed:
            changed.append((func.get("func_key"), logs))

    for func_key, logs in changed:
        db.update_function_event_logs(task_id, str(func_key), logs)

    db.add_event(
        task_id, STAGE, "info",
        "event resolution: %d/%d resolved (gigahorse=%d, openchain=%d, ambiguous=%d, unresolved=%d)" % (
            counts["gigahorse"] + counts["openchain"], counts["total"],
            counts["gigahorse"], counts["openchain"], counts["ambiguous"], counts["unresolved"],
        ),
        {"counts": counts, "details": details},
    )
    log.info("task %s: event resolution %s", task_id, counts)
    return {"counts": counts, "details": details}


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

    mutability = _infer_and_store_mutability(db, task_id)
    events = _resolve_event_topics(db, task_id)

    db.set_checkpoint(task_id, STAGE, 55)
    db.update_stage(task_id, STAGE, 55)
    db.add_event(task_id, STAGE, "info",
                 "resolve: %d resolved, %d ambiguous, %d unresolved" % (
                     resolved, ambiguous, unresolved),
                 {"resolved": resolved, "ambiguous": ambiguous, "unresolved": unresolved,
                  "mutability_counts": mutability.get("counts"),
                  "event_counts": events.get("counts"),
                  "details": resolution_details})
    log.info("task %s: resolve %d/%d resolved (%d ambiguous, %d unresolved)",
             task_id, resolved, len(public), ambiguous, unresolved)
    return {"resolved": resolved, "ambiguous": ambiguous, "unresolved": unresolved,
            "total": len(public), "mutability": mutability, "events": events}
