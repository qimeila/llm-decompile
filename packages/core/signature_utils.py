"""Helpers for canonical Solidity signatures and ABI selectors.

This module deliberately does not use Etherscan/Sourcify or any target-source
lookup.  It only normalises signatures/types and computes Ethereum selectors.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from packages.core.keccak import keccak256_hex

_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_STORAGE_RE = re.compile(r"\b(?:memory|calldata|storage)\b")
_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_TYPE_TOKEN_RE = re.compile(r"^(?:u?int\d*|bytes\d*|u?fixed(?:\d+x\d+)?)$")


def split_top_level(text: str, sep: str = ",") -> List[str]:
    """Split a Solidity list while respecting nested () and [] groups."""
    out: List[str] = []
    cur: List[str] = []
    paren = 0
    bracket = 0
    for ch in text:
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket -= 1
        if ch == sep and paren == 0 and bracket == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        out.append(tail)
    return out


def _is_type_keyword(token: str) -> bool:
    t = token.strip().lower()
    return t in {
        "address", "payable", "bool", "string", "bytes", "byte",
        "uint", "int", "fixed", "ufixed",
    } or bool(_TYPE_TOKEN_RE.match(t))




def parameter_name(raw: str) -> Optional[str]:
    """Return the variable/parameter name from a Solidity parameter item."""
    s = _COMMENT_RE.sub(" ", raw or "").strip()
    s = _STORAGE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split()
    if len(tokens) >= 2 and _IDENT_RE.match(tokens[-1]) and not _is_type_keyword(tokens[-1]):
        return tokens[-1]
    return None

def abi_type_from_param(raw: str) -> str:
    """Extract the canonical ABI type from a Solidity parameter/return item.

    Examples:
      "address payable recipient" -> "address"
      "uint256[] memory values"   -> "uint256[]"
      "bytes calldata data"       -> "bytes"
      "(address,uint256) memory"  -> "(address,uint256)"
    """
    s = _COMMENT_RE.sub(" ", raw or "").strip()
    s = _STORAGE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split()
    if len(tokens) >= 2 and _IDENT_RE.match(tokens[-1]) and not _is_type_keyword(tokens[-1]):
        # A trailing identifier is the parameter/variable name.
        s = " ".join(tokens[:-1])
    return canonical_abi_type(s)


def canonical_abi_type(raw: str) -> str:
    """Normalise a Solidity ABI type to its canonical signature spelling."""
    s = _COMMENT_RE.sub(" ", raw or "")
    s = _STORAGE_RE.sub(" ", s)
    s = re.sub(r"\s+", "", s)
    if s in ("addresspayable",):
        return "address"
    if s in ("uint", "int", "byte"):
        return {"uint": "uint256", "int": "int256", "byte": "bytes1"}[s]
    # Preserve array suffixes while canonicalising the base type.
    m = re.match(r"^(.*?)((?:\[[0-9]*\])+)$", s)
    if m and m.group(1):
        return canonical_abi_type(m.group(1)) + m.group(2)
    if s.startswith("(") and s.endswith(")"):
        inner = s[1:-1]
        parts = split_top_level(inner)
        return "(" + ",".join(canonical_abi_type(p) for p in parts) + ")"
    return s




def normalize_topic(value: Any) -> Optional[str]:
    """Normalise a 32-byte event topic to lowercase ``0x`` + 64 hex chars."""
    if value is None:
        return None
    raw = str(value).strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    if not raw or not re.fullmatch(r"[0-9a-f]+", raw) or len(raw) > 64:
        return None
    return "0x" + raw.rjust(64, "0")

def abi_type_from_abi_item(item: Dict[str, Any]) -> str:
    """Canonical ABI type from an ABI JSON input/output item."""
    t = str(item.get("type") or "")
    if t.startswith("tuple"):
        suffix = t[5:]
        components = item.get("components") or []
        return "(" + ",".join(abi_type_from_abi_item(c) for c in components) + ")" + suffix
    return canonical_abi_type(t)


def parse_signature(signature: str) -> Optional[Tuple[str, List[str]]]:
    """Parse ``name(type1,type2)`` into ``(name, canonical_types)``."""
    sig = (signature or "").strip()
    if "(" not in sig or not sig.endswith(")"):
        return None
    pos = sig.find("(")
    name = sig[:pos].strip()
    if not _IDENT_RE.match(name):
        return None
    inner = sig[pos + 1 : -1].strip()
    if not inner:
        return name, []
    args = [abi_type_from_param(x) for x in split_top_level(inner)]
    if any(not a for a in args):
        return None
    return name, args


def signature_from_parts(name: str, args: List[str]) -> Optional[str]:
    if not name or not _IDENT_RE.match(name):
        return None
    return "%s(%s)" % (name, ",".join(canonical_abi_type(a) for a in args))


def selector_from_signature(signature: str) -> Optional[str]:
    parsed = parse_signature(signature)
    if not parsed:
        return None
    name, args = parsed
    canonical = "%s(%s)" % (name, ",".join(args))
    return keccak256_hex(canonical.encode("utf-8"))[:10]


def selector_from_abi_function(item: Dict[str, Any]) -> Optional[str]:
    name = item.get("name")
    if item.get("type") != "function" or not name:
        return None
    args = [abi_type_from_abi_item(i) for i in (item.get("inputs") or [])]
    sig = signature_from_parts(str(name), args)
    return selector_from_signature(sig) if sig else None
