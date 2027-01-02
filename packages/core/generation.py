"""Post-generation checks and signature freezing for LLM function fragments."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from packages.core.dispatch import (
    apply_header,
    function_header_from_func,
    normalize_role_checks,
    parse_function,
)
from packages.core.signature_utils import parse_signature
from packages.core.templates import apply_reentrancy_template

_LOG_EMIT_RE = re.compile(r"\bemit\s+[A-Za-z_$]|\blog[0-4]\s*\(")
_NONPAYABLE_KEYWORD_RE = re.compile(r"\bnonpayable\b")
_NONPAYABLE_REQUIRE_RE = re.compile(
    r"\brequire\s*\(\s*msg\.value\s*==\s*0\s*(?:,[^;]*)?\)\s*;"
)
_NONPAYABLE_IF_RE = re.compile(
    r"\bif\s*\(\s*msg\.value\s*!=\s*0\s*\)\s*"
    r"(?:\{\s*revert\s*\(\s*\)\s*;\s*\}|revert\s*\(\s*\)\s*;)"
)
_NONPAYABLE_ASM_IF_RE = re.compile(
    r"\bif\s*\(\s*msg\.value\s*!=\s*0\s*\)\s*"
    r"\{\s*assembly\s*\{\s*revert\s*\([^;{}]*\)\s*;?\s*\}\s*\}",
    re.S,
)
_TLOAD_RE = re.compile(r"\b_tload\s*\(")
_TSTORE_RELEASE_RE = re.compile(r"\b_tstore\s*\([^,]+,\s*(?:0|uint256\(0\))\s*\)")
_CHAINID_NOT_MAINNET_RE = re.compile(r"block\.chainid\s*!=\s*1")


def _event_logs(func: Dict[str, Any]) -> List[Any]:
    value = func.get("event_logs") or []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def strip_nonpayable_guards(source: str) -> str:
    """Remove body-level msg.value guards made redundant by a nonpayable header."""
    source = _NONPAYABLE_REQUIRE_RE.sub("/* ABI-enforced value guard */", source)
    source = _NONPAYABLE_ASM_IF_RE.sub("/* ABI-enforced value guard */", source)
    source = _NONPAYABLE_IF_RE.sub("/* ABI-enforced value guard */", source)
    return source


def _target_mutability(func: Dict[str, Any]) -> Optional[str]:
    value = str(func.get("state_mutability") or "").strip().lower()
    return value if value in ("payable", "nonpayable", "view", "pure") else None


def _apply_entry_mutability(code: str, func: Dict[str, Any]) -> str:
    """Lock fallback/receive payable semantics to the inferred mutability."""
    parsed = parse_function(code)
    if not parsed or parsed.kind not in ("fallback", "receive"):
        return code
    target = _target_mutability(func)
    if parsed.kind == "receive":
        target = "payable"
    if target not in ("payable", "nonpayable", "view", "pure"):
        return code
    header = code[parsed.entry_start:parsed.brace_index]
    header = re.sub(r"\bpayable\b", " ", header).rstrip()
    if target == "payable":
        header += " payable"
    elif target in ("view", "pure"):
        header += " " + target
    return code[:parsed.entry_start] + header + code[parsed.brace_index:]


def normalize_generated_function(source: str, func: Dict[str, Any],
                                 template_matches: Optional[List[Dict[str, Any]]] = None
                                 ) -> Tuple[str, Optional[str], List[str]]:
    """Normalize deterministic patterns and freeze/restore the function header."""
    if not source:
        return source, None, ["empty source"]
    if "is_public" not in func:
        # Backward-compatible unit-test / embedder path with no ABI metadata.
        return source, None, []

    code = normalize_role_checks(source)
    # ABI JSON uses "nonpayable", but Solidity has no such keyword.  Some LLM
    # responses echo it into the function header even though the prompt says
    # to omit it; remove the token before parsing so a harmless wording error
    # cannot abort an otherwise valid function.
    code = _NONPAYABLE_KEYWORD_RE.sub("", code)
    parsed = parse_function(code)
    if not parsed:
        return code, None, ["no function declaration found"]

    if parsed.kind in ("fallback", "receive"):
        code = _apply_entry_mutability(code, func)
        parsed = parse_function(code)
        header = code[:parsed.brace_index].strip() if parsed else None
        return code, header, []

    if parsed.kind != "function":
        return code, None, []

    header = str(func.get("frozen_header") or "").strip() or None
    # A deterministic state_mutability is authoritative.  Rebuild the header
    # from metadata so a frozen/LLM header cannot silently keep an old
    # payable/view/pure keyword after the mutability stage has run.
    target_mut = _target_mutability(func)
    if target_mut:
        rebuilt = function_header_from_func(func, parsed)
        if rebuilt is not None:
            header = rebuilt
    if not header:
        header = function_header_from_func(func, parsed)
        if header is None and func.get("is_public"):
            raw = str(func.get("name") or "").strip()
            if parse_signature(raw):
                return code, None, ["function signature does not match ABI metadata"]

    if header:
        code = apply_header(code, header)
    else:
        header = code[:parsed.brace_index].strip()

    # For non-payable functions solc already emits the CALLVALUE guard.  Keep
    # generated bodies free of redundant msg.value guards so the frozen header
    # and body cannot disagree about value handling.
    if target_mut in ("nonpayable", "view", "pure"):
        code = strip_nonpayable_guards(code)

    code, template_match = apply_reentrancy_template(code)
    if template_match:
        if template_matches is not None:
            template_matches.append(template_match.as_dict())
        parsed = parse_function(code)
        if parsed and parsed.kind == "function":
            header = code[:parsed.brace_index].strip()
    return code, header, []


def validate_generated_function(source: str, func: Dict[str, Any]) -> List[str]:
    """Check semantic requirements that are deterministic from static metadata."""
    errors: List[str] = []
    logs = _event_logs(func)
    if logs:
        found = len(_LOG_EMIT_RE.findall(source or ""))
        if found < len(logs):
            errors.append(
                "missing event logs: TAC has %d LOG statement(s), source has %d emit/log"
                % (len(logs), found)
            )

    if _TLOAD_RE.search(source or ""):
        if not _TSTORE_RELEASE_RE.search(source or ""):
            errors.append("transient reentrancy guard has no _tstore(..., 0) release")
        if _CHAINID_NOT_MAINNET_RE.search(source or ""):
            errors.append("transient reentrancy guard chainid branch is inverted")

    # If normalization still changes the source, an inverted role check survived
    # (for example because the body shape was not recognized).
    if normalize_role_checks(source or "") != (source or ""):
        errors.append("role-registry success check is inverted")
    return errors
