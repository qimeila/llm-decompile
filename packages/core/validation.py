"""Deterministic Solidity fragment validation before aggregation/repair."""
from __future__ import annotations

import re
from typing import Any, Dict, List

_FUNC_RE = re.compile(r"\bfunction\s+[A-Za-z_]\w*\s*\(")
_FALLBACK_RE = re.compile(r"\bfallback\s*\(")
_RECEIVE_RE = re.compile(r"\breceive\s*\(")
_ILLEGAL_KEYWORDS = re.compile(r"\bnonpayable\b")
_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_VISIBILITY_RE = re.compile(r"\b(public|external|internal|private)\b")
_MUTABILITY_RE = re.compile(r"\b(payable|view|pure)\b")


def validate_function_source(code: str) -> List[str]:
    """Return deterministic validation errors for one LLM-generated fragment."""
    errors: List[str] = []
    if not code or not code.strip():
        return ["empty source"]

    # Comments may legitimately mention ABI-only words such as "nonpayable"
    # or contain braces/parentheses; run deterministic checks on code only.
    code_only = _COMMENT_RE.sub(" ", code)

    if not (_FUNC_RE.search(code_only) or _FALLBACK_RE.search(code_only)
            or _RECEIVE_RE.search(code_only)):
        errors.append("no Solidity function/fallback/receive definition found")
    if _ILLEGAL_KEYWORDS.search(code_only):
        errors.append("illegal Solidity keyword nonpayable (use payable/view/pure or omit it)")
    if re.search(r"\btload\s*\(", code_only) and "assembly" not in code_only:
        errors.append("tload must be called via assembly or _tload helper")
    if re.search(r"\btstore\s*\(", code_only) and "assembly" not in code_only:
        errors.append("tstore must be called via assembly or _tstore helper")

    # Balance check catches many truncated responses before solc.
    if code_only.count("{") != code_only.count("}"):
        errors.append("unbalanced braces in generated function")
    if code_only.count("(") != code_only.count(")"):
        errors.append("unbalanced parentheses in generated function")

    # Visibility/mutability sanity for each function signature line.
    for line in code.splitlines():
        if re.match(r"\s*function\b", line):
            vis = _VISIBILITY_RE.findall(line)
            mut = _MUTABILITY_RE.findall(line)
            if len(vis) > 1:
                errors.append("multiple visibility keywords in function signature")
            if len(mut) > 1:
                errors.append("multiple mutability keywords in function signature")
    return errors


def validate_function_result(row: Dict[str, Any]) -> List[str]:
    return validate_function_source(str(row.get("source") or ""))
