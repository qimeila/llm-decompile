"""Selector -> ABI signature resolution.

The target contract is usually unverified, so target-source lookup is never
used here.  Candidate names come from the public OpenChain signature database
and are accepted only when the canonical signature hashes back to the exact
on-chain selector.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

import httpx

from packages.core.signature_utils import (
    canonical_abi_type,
    parse_signature,
    selector_from_signature,
    signature_from_parts,
)

log = logging.getLogger("llm-decompile.signature-resolver")

OPENCHAIN_LOOKUP_URL = "https://api.openchain.xyz/signature-database/v1/lookup"
BATCH_SIZE = 40


def _candidate_from_item(selector: str, item: Any) -> Optional[Dict[str, Any]]:
    if isinstance(item, dict):
        raw = item.get("name") or item.get("signature") or ""
        has_verified = bool(item.get("hasVerifiedContract"))
        filtered = bool(item.get("filtered"))
    else:
        raw = str(item or "")
        has_verified = False
        filtered = False
    parsed = parse_signature(raw)
    if not parsed:
        return None
    name, args = parsed
    sig = signature_from_parts(name, args)
    if not sig or selector_from_signature(sig) != selector:
        return None
    return {
        "signature": sig,
        "args": args,
        "has_verified_contract": has_verified,
        "filtered": filtered,
    }


def lookup_openchain(selectors: Sequence[str], timeout: float = 15.0) -> Dict[str, List[Dict[str, Any]]]:
    """Look up selectors in OpenChain. Network failures are non-fatal."""
    wanted: List[str] = []
    for raw in selectors:
        if not raw:
            continue
        sel = str(raw).lower()
        if len(sel) == 10 and sel.startswith("0x") and sel not in wanted:
            wanted.append(sel)
    if not wanted:
        return {}

    out: Dict[str, List[Dict[str, Any]]] = {}
    for start in range(0, len(wanted), BATCH_SIZE):
        batch = wanted[start : start + BATCH_SIZE]
        try:
            resp = httpx.get(
                OPENCHAIN_LOOKUP_URL,
                params={"function": ",".join(batch), "filter": "false"},
                timeout=timeout,
            )
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("openchain lookup failed for %d selectors: %s", len(batch), exc)
            continue

        functions = (((body or {}).get("result") or {}).get("function") or {})
        if not isinstance(functions, dict):
            continue
        for sel in batch:
            raw_items = functions.get(sel) or []
            candidates: List[Dict[str, Any]] = []
            seen = set()
            for item in raw_items:
                cand = _candidate_from_item(sel, item)
                if not cand or cand["signature"] in seen:
                    continue
                seen.add(cand["signature"])
                candidates.append(cand)
            if candidates:
                out[sel] = candidates
        if start + BATCH_SIZE < len(wanted):
            time.sleep(0.1)
    return out


def _score_candidate(candidate: Dict[str, Any], heimdall_args: Optional[Sequence[str]]) -> int:
    score = 2 if candidate.get("has_verified_contract") else 0
    if not heimdall_args:
        return score
    hinted = [canonical_abi_type(a) for a in heimdall_args]
    args = list(candidate.get("args") or [])
    if args == hinted:
        score += 30
    elif len(args) == len(hinted):
        score += 10
    elif len(args) > len(hinted) and args[: len(hinted)] == hinted:
        # Heimdall often returns only a prefix of the real argument list.
        score += 8
    elif len(args) < len(hinted):
        score -= 15
    return score


def choose_signature(selector: str, candidates: Sequence[Dict[str, Any]],
                     heimdall_args: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Choose a signature only when the evidence is unambiguous.

    Returns a dict with ``status`` in ``resolved|ambiguous|unresolved``.
    A 4-byte collision is never resolved by "first result wins".
    """
    selector = str(selector or "").lower()
    valid: List[Dict[str, Any]] = []
    seen = set()
    for item in candidates:
        cand = _candidate_from_item(selector, item)
        if not cand or cand["signature"] in seen:
            continue
        seen.add(cand["signature"])
        cand["score"] = _score_candidate(cand, heimdall_args)
        valid.append(cand)

    if not valid:
        return {"status": "unresolved", "signature": None, "args": [],
                "candidates": [], "source": "openchain"}
    if len(valid) == 1:
        chosen = valid[0]
        return {
            "status": "resolved",
            "signature": chosen["signature"],
            "args": list(chosen["args"]),
            "candidates": valid,
            "source": "openchain",
        }

    ranked = sorted(valid, key=lambda c: (-int(c.get("score") or 0), c["signature"]))
    top = ranked[0]
    second = ranked[1]
    if int(top.get("score") or 0) > int(second.get("score") or 0):
        return {
            "status": "resolved",
            "signature": top["signature"],
            "args": list(top["args"]),
            "candidates": ranked,
            "source": "openchain",
        }
    return {
        "status": "ambiguous",
        "signature": None,
        "args": [],
        "candidates": ranked,
        "source": "openchain",
    }


def resolve_function_name(func: Dict[str, Any], candidates: Sequence[Dict[str, Any]],
                          heimdall_args: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Resolve one public function row, preferring an already-valid signature."""
    selector = str(func.get("selector") or "").lower()
    raw_name = str(func.get("name") or "").strip()

    # Gigahorse sometimes returns a real signature.  Keep it only when its
    # canonical selector actually matches the dispatcher selector.
    parsed = parse_signature(raw_name)
    if parsed and selector_from_signature(raw_name) == selector:
        name, args = parsed
        sig = signature_from_parts(name, args)
        return {
            "status": "resolved",
            "signature": sig,
            "args": args,
            "candidates": [{"signature": sig, "args": args,
                            "has_verified_contract": False, "filtered": False}],
            "source": "gigahorse",
        }

    return choose_signature(selector, candidates, heimdall_args=heimdall_args)
