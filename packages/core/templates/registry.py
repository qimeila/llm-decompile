"""Registry and deterministic application of vendored Solidity templates.

Only patterns that can be identified from bytecode/TAC/source are applied.
Unknown patterns stay on the LLM path; templates never silently guess a
version.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from packages.core.dispatch import parse_function

log = logging.getLogger("llm-decompile.templates")

# Effective source of Solady ReentrancyGuardTransient (MIT), kept inline in
# every generated contract so the output remains self-contained.
REENTRANCY_GUARD_HEADER = r'''
    // Vendored from Solady ReentrancyGuardTransient (MIT).
    uint256 private constant _REENTRANCY_GUARD_SLOT = 0x8000000000ab143c06;

    modifier nonReentrant() {
        uint256 s = _REENTRANCY_GUARD_SLOT;
        if (block.chainid == 1) {
            assembly {
                if tload(s) {
                    mstore(0x00, s)
                    revert(0x1c, 0x04)
                }
                tstore(s, address())
            }
        } else {
            assembly {
                if eq(sload(s), address()) {
                    mstore(0x00, s)
                    revert(0x1c, 0x04)
                }
                sstore(s, address())
            }
        }
        _;
        if (block.chainid == 1) {
            assembly { tstore(s, 0) }
        } else {
            assembly { sstore(s, s) }
        }
    }
'''

PROXY_TEMPLATES: Dict[str, Dict[str, str]] = {
    "eip1167": {
        "id": "eip1167.minimal_proxy.v1",
        "kind": "proxy_shell",
        "upstream": "EIP-1167",
        "version": "EIP-1167",
        "license": "CC0 / EIP",
        "source": "packages/core/templates/vendor/eip/EIP1167MinimalProxy.sol",
    },
    "eip1167-vanity": {
        "id": "eip1167.minimal_proxy.vanity.v1",
        "kind": "proxy_shell",
        "upstream": "EIP-1167",
        "version": "EIP-1167",
        "license": "CC0 / EIP",
        "source": "packages/core/templates/vendor/eip/EIP1167MinimalProxy.sol",
    },
    "eip1967": {
        "id": "openzeppelin.erc1967_proxy.v4.7",
        "kind": "proxy_shell",
        "upstream": "OpenZeppelin Contracts",
        "version": "4.7.0",
        "license": "MIT",
        "source": "packages/core/templates/vendor/openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol",
    },
    "eip1967-beacon": {
        "id": "openzeppelin.beacon_proxy.v4.8",
        "kind": "proxy_shell",
        "upstream": "OpenZeppelin Contracts",
        "version": "4.8.0",
        "license": "MIT",
        "source": "packages/core/templates/vendor/openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol",
    },
    "eip2535": {
        "id": "eip2535.diamond_proxy.v1",
        "kind": "proxy_shell",
        "upstream": "EIP-2535",
        "version": "EIP-2535",
        "license": "CC0 / EIP",
        "source": "packages/core/templates/vendor/eip/DiamondProxy.sol",
    },
}


@dataclass(frozen=True)
class TemplateMatch:
    template_id: str
    kind: str
    upstream: str
    version: str
    license: str
    evidence: Tuple[str, ...] = ()
    removed_blocks: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "template_id": self.template_id,
            "kind": self.kind,
            "upstream": self.upstream,
            "version": self.version,
            "license": self.license,
            "evidence": list(self.evidence),
            "removed_blocks": self.removed_blocks,
        }


def proxy_template_info(proxy_info: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    if not proxy_info or not proxy_info.get("is_proxy"):
        return None
    proxy_type = str(proxy_info.get("proxy_type") or "").lower()
    info = PROXY_TEMPLATES.get(proxy_type)
    return dict(info) if info else None


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def _find_matching(text: str, start: int, open_ch: str = "{", close_ch: str = "}") -> int:
    depth = 0
    i = start
    quote = None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_top_level_if_blocks(body: str) -> List[Tuple[int, int]]:
    """Find top-level if/else blocks in a function body."""
    blocks: List[Tuple[int, int]] = []
    i = 0
    depth = 0
    while i < len(body):
        if (depth == 0 and body.startswith("if", i)
                and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] == "_"))
                and (i + 2 == len(body) or not (body[i + 2].isalnum() or body[i + 2] == "_"))):
            p = _skip_ws(body, i + 2)
            if p < len(body) and body[p] == "(":
                close_paren = _find_matching(body, p, "(", ")")
                if close_paren < 0:
                    i += 1
                    continue
                k = _skip_ws(body, close_paren + 1)
                if k < len(body) and body[k] == "{":
                    close_brace = _find_matching(body, k)
                    if close_brace < 0:
                        i += 1
                        continue
                    end = close_brace + 1
                    j = _skip_ws(body, end)
                    if body.startswith("else", j):
                        e = _skip_ws(body, j + 4)
                        if e < len(body) and body[e] == "{" :
                            eb = _find_matching(body, e)
                            if eb >= 0:
                                end = eb + 1
                        elif body.startswith("if", e):
                            # Keep simple: include through the next top-level block.
                            sub = _find_top_level_if_blocks(body[e:])
                            if sub:
                                end = e + sub[0][1]
                    blocks.append((i, end))
                    i = end
                    continue
        if body[i] == "{":
            depth += 1
        elif body[i] == "}":
            depth = max(0, depth - 1)
        i += 1
    return blocks


def _is_guard_block(text: str) -> bool:
    has_slot = "0x8000000000ab143c06" in text.lower()
    has_transient = "_tload" in text or "_tstore" in text
    has_persistent = "_sload" in text or "_sstore" in text
    return has_slot or (("block.chainid" in text) and (has_transient or has_persistent))


def _add_modifier(header: str, modifier: str = "nonReentrant") -> str:
    if re.search(r"\b%s\b" % re.escape(modifier), header):
        return header
    m = re.search(r"\b(public|external|internal|private)\b(?:\s+(?:payable|view|pure))?", header)
    if m:
        rest = header[m.end():].lstrip()
        return header[:m.end()] + " " + modifier + ((" " + rest) if rest else "")
    r = re.search(r"\breturns\b", header)
    if r:
        return header[:r.start()].rstrip() + " " + modifier + " " + header[r.start():]
    return header.rstrip() + " " + modifier + " "


def apply_reentrancy_template(source: str) -> Tuple[str, Optional[TemplateMatch]]:
    """Replace an inline Solady guard with the vendored nonReentrant modifier.

    The transformation only runs when a top-level guard block is visibly
    identifiable (guard slot or TLOAD/TSTORE + chainid). Unrecognized patterns
    are left untouched.
    """
    if not source:
        return source, None
    parsed = parse_function(source)
    if not parsed or parsed.kind != "function" or parsed.mutability in ("view", "pure"):
        return source, None
    has_transient = "_tload" in source or "_tstore" in source
    has_guard_slot = "0x8000000000ab143c06" in source.lower()
    if not has_transient and not has_guard_slot:
        return source, None
    close = _find_matching(source, parsed.brace_index)
    if close < 0:
        return source, None
    body = source[parsed.brace_index + 1:close]
    blocks = _find_top_level_if_blocks(body)
    guard_blocks = [(a, b) for a, b in blocks if _is_guard_block(body[a:b])]
    # A function that declares the Solady guard slot but whose LLM output
    # omitted the inline guard still needs the vendored modifier.  This is
    # common when the model preserves the slot constant but drops the
    # transient TLOAD/TSTORE block.  Do not guess when neither the slot nor
    # TLOAD/TSTORE is present.
    if not guard_blocks and not has_guard_slot:
        return source, None
    new_body = body
    for a, b in sorted(guard_blocks, reverse=True):
        new_body = new_body[:a] + new_body[b:]
    header = _add_modifier(source[:parsed.brace_index])
    new_source = header + " {" + new_body + "}" + source[close + 1:]
    evidence = ["guard_slot"]
    if has_transient:
        evidence.append("tload_tstore")
    match = TemplateMatch(
        template_id="solady.reentrancy_guard_transient.v1",
        kind="reentrancy_guard",
        upstream="Solady",
        version="ReentrancyGuardTransient",
        license="MIT",
        evidence=tuple(evidence),
        removed_blocks=len(guard_blocks),
    )
    log.info("template applied: %s source=reentrancy_guard removed_blocks=%d",
             match.template_id, match.removed_blocks)
    return new_source, match
