"""Event topic -> ABI event signature resolution.

Event names are not inferred from target source code.  We accept candidates
from the public OpenChain signature database only when the canonical event
signature hashes back to the exact on-chain topic0.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Sequence

import httpx

from packages.core.keccak import keccak256_hex
from packages.core.signature_utils import normalize_topic, parse_signature, signature_from_parts

log = logging.getLogger("llm-decompile.event-resolver")

OPENCHAIN_LOOKUP_URL = "https://api.openchain.xyz/signature-database/v1/lookup"
BATCH_SIZE = 40


def _candidate_from_item(topic: str, item: Any) -> Optional[Dict[str, Any]]:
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
    signature = signature_from_parts(name, args)
    if not signature:
        return None
    if keccak256_hex(signature.encode("utf-8")).lower() != topic:
        return None
    return {
        "signature": signature,
        "args": list(args),
        "has_verified_contract": has_verified,
        "filtered": filtered,
        "source": "openchain",
    }


def lookup_openchain_events(topics: Sequence[str], timeout: float = 15.0
                            ) -> Dict[str, List[Dict[str, Any]]]:
    """Look up event topics in OpenChain.  Network failures are non-fatal."""
    wanted: List[str] = []
    for raw in topics:
        topic = normalize_topic(raw)
        if topic and topic not in wanted:
            wanted.append(topic)
    if not wanted:
        return {}

    out: Dict[str, List[Dict[str, Any]]] = {}
    for start in range(0, len(wanted), BATCH_SIZE):
        batch = wanted[start:start + BATCH_SIZE]
        try:
            resp = httpx.get(
                OPENCHAIN_LOOKUP_URL,
                params={"event": ",".join(batch), "filter": "false"},
                timeout=timeout,
            )
            resp.raise_for_status()
            body = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("openchain event lookup failed for %d topics: %s", len(batch), exc)
            continue

        events = (((body or {}).get("result") or {}).get("event") or {})
        if not isinstance(events, dict):
            continue
        for topic in batch:
            raw_items = events.get(topic) or []
            candidates: List[Dict[str, Any]] = []
            seen = set()
            for item in raw_items:
                cand = _candidate_from_item(topic, item)
                if not cand or cand["signature"] in seen:
                    continue
                seen.add(cand["signature"])
                candidates.append(cand)
            if candidates:
                out[topic] = candidates
        if start + BATCH_SIZE < len(wanted):
            time.sleep(0.1)
    return out


def _score_candidate(candidate: Dict[str, Any], topic_count: int) -> int:
    """Rank a valid event candidate using available static evidence.

    A LOGn has n topics: topic0 is the event signature and topics 1..n-1 are
    indexed parameters.  Therefore an event with fewer than n-1 parameters can
    never produce this log.  We do not know which parameters are indexed from
    the topic count alone, so the score only prefers candidates that can
    accommodate the observed topic count.
    """
    score = 2 if candidate.get("has_verified_contract") else 0
    args = list(candidate.get("args") or [])
    needed_indexed = max(0, int(topic_count) - 1)
    if len(args) < needed_indexed:
        return -1000
    score += 1
    if not candidate.get("filtered"):
        score += 1
    return score


def choose_event_signature(topic: str, candidates: Sequence[Dict[str, Any]],
                           topic_count: int = 1) -> Dict[str, Any]:
    """Choose an event signature only when the evidence is unambiguous."""
    topic = normalize_topic(topic) or str(topic or "").lower()
    valid: List[Dict[str, Any]] = []
    seen = set()
    for item in candidates:
        cand = _candidate_from_item(topic, item)
        if not cand or cand["signature"] in seen:
            continue
        seen.add(cand["signature"])
        cand["score"] = _score_candidate(cand, topic_count)
        if cand["score"] > -1000:
            valid.append(cand)

    if not valid:
        return {
            "status": "unresolved",
            "signature": None,
            "args": [],
            "candidates": [],
            "source": "openchain",
        }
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
