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
_NONPAYABLE_REQUIRE_RE = re.compile(
    r"\brequire\s*\(\s*msg\.value\s*==\s*0\s*(?:,[^;]*)?\)\s*;"
)
_NONPAYABLE_IF_RE = re.compile(
    r"\bif\s*\(\s*msg\.value\s*!=\s*0\s*\)\s*"
    r"(?:\{\s*revert\s*\(\s*\)\s*;\s*\}|revert\s*\(\s*\)\s*;)"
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
    source = _NONPAYABLE_REQUIRE_RE.sub("/* nonpayable guard enforced by ABI */", source)
    source = _NONPAYABLE_IF_RE.sub("/* nonpayable guard enforced by ABI */", source)
    return source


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
    parsed = parse_function(code)
    if not parsed:
        return code, None, ["no function declaration found"]

    if parsed.kind != "function":
        return code, None, []

    header = str(func.get("frozen_header") or "").strip() or None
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
