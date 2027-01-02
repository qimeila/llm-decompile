"""Solidity fragment parsing and selector-preserving fallback dispatch.

If a recovered function name does not reproduce the original 4-byte selector,
we cannot expose it as a named public function: solc would assign a different
selector.  Instead the fragment is kept as an internal implementation and a
single fallback dispatcher routes ``msg.sig`` to it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from packages.core.signature_utils import (
    abi_type_from_abi_item,
    abi_type_from_param,
    canonical_abi_type,
    parameter_name,
    parse_signature,
    selector_from_signature,
    selector_from_abi_function,
    signature_from_parts,
)

_ENTRY_RE = re.compile(r"(?m)^\s*(function|fallback|receive)\b")
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_RETURNS_RE = re.compile(r"\breturns\b")


@dataclass
class ParsedFunction:
    kind: str
    name: Optional[str]
    entry_start: int
    brace_index: int
    param_open: Optional[int]
    param_close: Optional[int]
    returns_start: Optional[int]
    returns_end: Optional[int]
    params: List[str] = field(default_factory=list)
    param_names: List[str] = field(default_factory=list)
    param_locations: List[Optional[str]] = field(default_factory=list)
    param_payable: List[bool] = field(default_factory=list)
    returns: List[str] = field(default_factory=list)
    return_names: List[Optional[str]] = field(default_factory=list)
    return_locations: List[Optional[str]] = field(default_factory=list)
    visibility: Optional[str] = None
    mutability: str = "nonpayable"

    @property
    def is_external_entry(self) -> bool:
        if self.kind in ("fallback", "receive"):
            return True
        return self.visibility in ("public", "external")

    @property
    def selector(self) -> Optional[str]:
        if self.kind != "function" or not self.name:
            return None
        sig = signature_from_parts(self.name, self.params)
        return selector_from_signature(sig) if sig else None


def _find_matching(text: str, start: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for i in range(start, len(text)):
        if text[i] == open_ch:
            depth += 1
        elif text[i] == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _find_brace(text: str, start: int) -> int:
    paren = 0
    bracket = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket -= 1
        elif ch == "{" and paren == 0 and bracket == 0:
            return i
    return -1


def _split_params(text: str) -> List[str]:
    from packages.core.signature_utils import split_top_level
    return split_top_level(text) if text.strip() else []


def parse_function(source: str) -> Optional[ParsedFunction]:
    """Parse the first function/fallback/receive declaration in a fragment."""
    if not source:
        return None
    m = _ENTRY_RE.search(source)
    if not m:
        return None
    kind = m.group(1)
    pos = m.end()
    name: Optional[str] = None
    param_open: Optional[int] = None
    param_close: Optional[int] = None

    if kind == "function":
        while pos < len(source) and source[pos].isspace():
            pos += 1
        nm = _IDENT_RE.match(source, pos)
        if not nm:
            return None
        name = nm.group(0)
        pos = nm.end()
        while pos < len(source) and source[pos].isspace():
            pos += 1
        if pos >= len(source) or source[pos] != "(":
            return None
        param_open = pos
        param_close = _find_matching(source, pos, "(", ")")
        if param_close < 0:
            return None
    else:
        while pos < len(source) and source[pos].isspace():
            pos += 1
        if pos < len(source) and source[pos] == "(":
            param_open = pos
            param_close = _find_matching(source, pos, "(", ")")
            if param_close < 0:
                return None
            pos = param_close + 1

    brace = _find_brace(source, pos)
    if brace < 0:
        return None

    # Parse the modifier section between ')' and 'returns'/'{'.
    mod_start = (param_close + 1) if param_close is not None else pos
    mod_end = brace
    returns_start: Optional[int] = None
    returns_end: Optional[int] = None
    after_params = source[mod_start:brace]
    rm = _RETURNS_RE.search(after_params)
    if rm:
        returns_start = mod_start + rm.start()
        rp = after_params.find("(", rm.end())
        if rp >= 0:
            rp_abs = mod_start + rp
            returns_end = _find_matching(source, rp_abs, "(", ")")
            if returns_end < 0:
                returns_end = brace - 1
        mod_end = returns_start

    mods = source[mod_start:mod_end]
    vis_match = re.search(r"\b(public|external|internal|private)\b", mods)
    mut_match = re.search(r"\b(payable|view|pure)\b", mods)
    visibility = vis_match.group(1) if vis_match else None
    mutability = mut_match.group(1) if mut_match else "nonpayable"

    params: List[str] = []
    param_names: List[str] = []
    param_locations: List[Optional[str]] = []
    param_payable: List[bool] = []
    if param_open is not None and param_close is not None:
        raw_params = source[param_open + 1:param_close]
        for index, raw in enumerate(_split_params(raw_params)):
            params.append(abi_type_from_param(raw))
            param_names.append(parameter_name(raw) or ("arg%d" % index))
            loc = re.search(r"\b(memory|calldata|storage)\b", raw)
            param_locations.append(loc.group(1) if loc else None)
            param_payable.append(bool(re.search(r"\baddress\s+payable\b", raw)))

    returns: List[str] = []
    return_names: List[Optional[str]] = []
    return_locations: List[Optional[str]] = []
    if returns_start is not None and returns_end is not None:
        inner = source[returns_start:returns_end + 1]
        p = inner.find("(")
        q = inner.rfind(")")
        if p >= 0 and q > p:
            for raw in _split_params(inner[p + 1:q]):
                returns.append(abi_type_from_param(raw))
                return_names.append(parameter_name(raw))
                loc = re.search(r"\b(memory|calldata|storage)\b", raw)
                return_locations.append(loc.group(1) if loc else None)

    return ParsedFunction(
        kind=kind,
        name=name,
        entry_start=m.start(),
        brace_index=brace,
        param_open=param_open,
        param_close=param_close,
        returns_start=returns_start,
        returns_end=returns_end,
        params=params,
        param_names=param_names,
        param_locations=param_locations,
        param_payable=param_payable,
        returns=returns,
        return_names=return_names,
        return_locations=return_locations,
        visibility=visibility,
        mutability=mutability,
    )


def _rewrite_function_header(source: str, parsed: ParsedFunction) -> str:
    """Turn a public/external fragment into an internal function definition."""
    prefix = source[:parsed.entry_start]
    header = source[parsed.entry_start:parsed.brace_index]
    body = source[parsed.brace_index:]

    if parsed.param_open is None or parsed.param_close is None:
        return source

    base = parsed.entry_start
    param_open = parsed.param_open - base
    param_close = parsed.param_close - base
    param_seg = header[param_open:param_close + 1]
    # internal functions cannot take calldata parameters in this generated style.
    param_seg = re.sub(r"\bcalldata\b", "memory", param_seg)

    mod_start = param_close + 1
    mod_end = (parsed.returns_start - base) if parsed.returns_start is not None else len(header)
    mods = header[mod_start:mod_end]
    mods = re.sub(r"\b(public|external)\b", "internal", mods, count=1)
    # payable is illegal on internal functions; the fallback wrapper enforces
    # the original nonpayable check when needed.
    mods = re.sub(r"\bpayable\b", " ", mods, count=1)
    mods = re.sub(r"\boverride(?:\s*\([^)]*\))?", " ", mods)
    if not re.search(r"\binternal\b", mods):
        mods = " internal" + mods

    rebuilt = header[:param_open] + param_seg + mods + header[mod_end:]
    return prefix + rebuilt + body


def make_internal(source: str, parsed: Optional[ParsedFunction] = None) -> Optional[str]:
    """Return a source fragment safe to include as an internal function."""
    parsed = parsed or parse_function(source)
    if not parsed or parsed.kind != "function":
        return None
    return _rewrite_function_header(source, parsed)


def make_fallback_internal(source: str, parsed: Optional[ParsedFunction] = None,
                           name: str = "_decompiled_fallback") -> Optional[str]:
    """Turn an existing fallback/receive body into a callable internal function."""
    parsed = parsed or parse_function(source)
    if not parsed or parsed.kind not in ("fallback", "receive"):
        return None
    body = source[parsed.brace_index:]
    return "function %s() internal %s" % (name, body)


_ROLE_SELECTORS = (
    "563bc5e1", "6ac5f9eb", "2b62b955", "71645909", "dbafb6e5",
)
_ROLE_SELECTOR_RE = re.compile(r"0x(?:%s)" % "|".join(_ROLE_SELECTORS), re.I)
_ROLE_ASSIGN_RE = re.compile(
    r"\(\s*bool\s+([A-Za-z_$][A-Za-z0-9_$]*)[^;]*?=\s*[^;]*?staticcall\s*\([^;]*?0x(?:%s)[^;]*?;"
    % "|".join(_ROLE_SELECTORS),
    re.S | re.I,
)


def normalize_role_checks(source: str) -> str:
    """Normalise the common inverted role-registry check pattern.

    A role registry call returns success when the caller is authorised.  Some
    LLM outputs emit ``if (ok) revert(...)`` instead of ``if (!ok)``.  This
    function fixes that deterministic control-flow inversion while leaving
    already-correct checks untouched.
    """
    if not source or not _ROLE_SELECTOR_RE.search(source):
        return source
    replacements: List[Tuple[int, int, str]] = []
    for match in _ROLE_ASSIGN_RE.finditer(source):
        var = match.group(1)
        start = match.end()
        window = source[start:start + 1200]
        if_m = re.search(r"if\s*\(\s*%s\s*\)" % re.escape(var), window)
        if not if_m:
            continue
        abs_start = start + if_m.start()
        abs_end = start + if_m.end()
        body = source[abs_end:abs_end + 500]
        if "revert" not in body:
            continue
        old = source[abs_start:abs_end]
        new = "if (!%s)" % var
        replacements.append((abs_start, abs_end, new))
    for start, end, new in sorted(replacements, reverse=True):
        source = source[:start] + new + source[end:]
    return source


def _dynamic_type(typ: str) -> bool:
    t = canonical_abi_type(typ)
    return t in ("bytes", "string") or t.endswith("]") or t.startswith("(")


def _decl_type(typ: str, location: Optional[str], internal: bool = False) -> str:
    if not _dynamic_type(typ):
        return canonical_abi_type(typ)
    if internal:
        loc = "memory"
    else:
        # Normalized headers use public visibility; calldata is not valid for
        # public function parameters, so use memory.
        loc = "memory" if location in (None, "calldata") else location
    return "%s %s" % (canonical_abi_type(typ), loc)


def function_header_from_func(func: Dict[str, Any],
                              parsed: Optional[ParsedFunction] = None) -> Optional[str]:
    """Build a stable Solidity header from ABI metadata + the LLM's param names."""
    if parsed is None or parsed.kind != "function" or not parsed.name:
        return None
    raw_name = str(func.get("name") or "").strip()
    sig = parse_signature(raw_name)
    is_public = bool(func.get("is_public"))

    if is_public and sig:
        target_name, target_args = sig[0], list(sig[1])
    else:
        target_name = parsed.name
        target_args = list(parsed.params)

    meta_args = [canonical_abi_type(x) for x in (func.get("param_types") or []) if x]
    if meta_args and len(meta_args) == len(parsed.param_names):
        target_args = meta_args
    if len(target_args) != len(parsed.param_names):
        # Resolved public signatures are authoritative; unresolved/internal
        # functions may have incomplete Heimdall prototypes, so keep the
        # source's inferred parameters when they cannot be matched.
        if is_public and sig:
            return None
        target_args = list(parsed.params)

    param_names = parsed.param_names or ["arg%d" % i for i in range(len(target_args))]
    locations = parsed.param_locations
    if len(locations) != len(target_args):
        locations = [None] * len(target_args)
    params = ", ".join(
        "%s %s" % (_decl_type(typ, loc, internal=not is_public), name)
        for typ, loc, name in zip(target_args, locations, param_names)
    )

    # Output types remain derived from the generated function header (the
    # resolver only stores Heimdall output hints).  Mutability is handled
    # below from deterministic TAC/call-graph metadata when available.
    target_returns = list(parsed.returns)

    return_names = parsed.return_names
    if len(return_names) != len(target_returns):
        return_names = [None] * len(target_returns)
    return_locations = parsed.return_locations
    if len(return_locations) != len(target_returns):
        return_locations = [None] * len(target_returns)
    returns = ""
    if target_returns:
        parts = []
        for typ, name, loc in zip(target_returns, return_names, return_locations):
            rendered = _decl_type(typ, loc, internal=False)
            parts.append("%s %s" % (rendered, name) if name else rendered)
        returns = " returns (%s)" % ", ".join(parts)

    # The mutability inferred from TAC/call graph is authoritative when it is
    # present.  LLM output is only used as a fallback for old/embedded rows
    # that have no deterministic inference yet.
    raw_state = str(func.get("state_mutability") or "").strip().lower()
    state_mutability = raw_state if raw_state in ("payable", "view", "pure", "nonpayable") else parsed.mutability
    if not is_public and state_mutability == "payable":
        state_mutability = "nonpayable"
    mut = "" if state_mutability in ("", "nonpayable") else " " + state_mutability
    visibility = "public" if is_public else "internal"
    return "function %s(%s) %s%s%s" % (target_name, params, visibility, mut, returns)


def apply_header(source: str, header: Optional[str]) -> str:
    """Replace a fragment's declaration header while preserving its body."""
    if not header:
        return source
    parsed = parse_function(source)
    if not parsed or parsed.kind != "function":
        return source
    return header.rstrip() + " " + source[parsed.brace_index:]


def function_signature(func: Dict[str, Any]) -> str:
    """Return a canonical ``name(types)`` label for prompts/call relations."""
    header = str(func.get("frozen_header") or "").strip()
    if header:
        parsed = parse_function(header + " {}")
        if parsed and parsed.name:
            sig = signature_from_parts(parsed.name, parsed.params)
            if sig:
                return sig
    raw = str(func.get("name") or "").strip()
    parsed_sig = parse_signature(raw)
    if parsed_sig:
        sig = signature_from_parts(parsed_sig[0], parsed_sig[1])
        if sig:
            return sig
    args = [canonical_abi_type(x) for x in (func.get("param_types") or []) if x]
    return "func_%s(%s)" % (func.get("func_key") or "?", ",".join(args))


def make_route(func: Dict[str, Any], source: str,
               parsed: Optional[ParsedFunction] = None) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Return (internal_source, route_metadata) for a selector-mismatched public fn."""
    parsed = parsed or parse_function(source)
    if not parsed or parsed.kind != "function" or not parsed.name:
        return None, None
    selector = str(func.get("selector") or "").lower()
    if not selector or selector == "0x00000000":
        return None, None
    internal_source = make_internal(source, parsed)
    if not internal_source:
        return None, None
    state_mutability = str(func.get("state_mutability") or "").lower()
    if not state_mutability:
        state_mutability = parsed.mutability
    route = {
        "func_key": func.get("func_key"),
        "selector": selector,
        "name": parsed.name,
        "params": list(parsed.params),
        "param_payable": list(parsed.param_payable),
        "returns": list(parsed.returns),
        "payable": state_mutability == "payable",
    }
    return internal_source, route


def render_route(route: Dict[str, Any]) -> str:
    """Render one selector branch for a fallback dispatcher."""
    sel = str(route.get("selector") or "").lower()
    name = str(route.get("name") or "")
    params = list(route.get("params") or [])
    param_payable = list(route.get("param_payable") or [])
    returns = list(route.get("returns") or [])
    lines: List[str] = ["    if (msg.sig == %s) {" % sel]
    if not route.get("payable"):
        lines.append("        require(msg.value == 0);")
    if params:
        decls = ", ".join("%s _a%d" % (t, i) for i, t in enumerate(params))
        types = ", ".join(params)
        lines.append("        (%s) = abi.decode(msg.data[4:], (%s));" % (decls, types))
    args: List[str] = []
    for i in range(len(params)):
        if param_payable[i] and params[i] == "address":
            args.append("payable(_a%d)" % i)
        else:
            args.append("_a%d" % i)
    call = "%s(%s)" % (name, ", ".join(args))
    if not returns:
        lines.append("        %s;" % call)
        lines.append("        return;")
    elif len(returns) == 1:
        lines.append("        %s _r0 = %s;" % (returns[0], call))
        lines.append("        bytes memory _ret = abi.encode(_r0);")
        lines.append("        assembly { return(add(_ret, 0x20), mload(_ret)) }")
    else:
        decls = ", ".join("%s _r%d" % (t, i) for i, t in enumerate(returns))
        lines.append("        (%s) = %s;" % (decls, call))
        rets = ", ".join("_r%d" % i for i in range(len(returns)))
        lines.append("        bytes memory _ret = abi.encode(%s);" % rets)
        lines.append("        assembly { return(add(_ret, 0x20), mload(_ret)) }")
    lines.append("    }")
    return "\n".join(lines)


def render_fallback_router(routes: List[Dict[str, Any]],
                           fallback_impl: Optional[str] = None) -> str:
    if not routes:
        return ""
    lines = ["fallback() external payable {"]
    for route in routes:
        lines.append(render_route(route))
    if fallback_impl:
        lines.append("    %s();" % fallback_impl)
        lines.append("    return;")
    else:
        lines.append("    revert();")
    lines.append("}")
    return "\n".join(lines)


def abi_metadata_check(functions: List[Dict[str, Any]], abi: Any) -> Dict[str, Any]:
    """Check compiled ABI inputs/outputs/mutability against resolved metadata."""
    by_selector: Dict[str, Dict[str, Any]] = {}
    if isinstance(abi, list):
        for item in abi:
            sel = selector_from_abi_function(item)
            if sel:
                by_selector[sel] = item
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    for func in functions:
        if not func.get("is_public"):
            continue
        selector = str(func.get("selector") or "").lower()
        item = by_selector.get(selector)
        if not selector or not item:
            continue
        sig = parse_signature(str(func.get("name") or ""))
        if not sig:
            continue
        expected_inputs = [canonical_abi_type(x) for x in (func.get("param_types") or [])]
        if not expected_inputs:
            expected_inputs = list(sig[1])
        actual_inputs = [abi_type_from_abi_item(x) for x in (item.get("inputs") or [])]
        if expected_inputs != actual_inputs:
            errors.append({
                "func_key": func.get("func_key"),
                "field": "inputs",
                "expected": expected_inputs,
                "actual": actual_inputs,
            })
        expected_outputs = [canonical_abi_type(x) for x in (func.get("output_types") or [])]
        actual_outputs = [abi_type_from_abi_item(x) for x in (item.get("outputs") or [])]
        if expected_outputs and expected_outputs != actual_outputs:
            warnings.append({
                "func_key": func.get("func_key"),
                "field": "outputs",
                "expected": expected_outputs,
                "actual": actual_outputs,
            })
        expected_mut = str(func.get("state_mutability") or "").lower()
        actual_mut = str(item.get("stateMutability") or "").lower()
        if expected_mut and expected_mut != actual_mut:
            mismatch = {
                "func_key": func.get("func_key"),
                "field": "stateMutability",
                "expected": expected_mut,
                "actual": actual_mut,
                "source": func.get("mutability_source"),
                "confidence": func.get("mutability_confidence"),
            }
            # A mismatch against high/medium-confidence TAC inference means
            # the generated header escaped the mutability lock.  Treat it as
            # an error so aggregate can repair the affected function.  Weak
            # Heimdall/legacy hints remain warnings.
            source = str(func.get("mutability_source") or "").lower()
            confidence = str(func.get("mutability_confidence") or "").lower()
            authoritative = (
                ("static" in source or "trace" in source)
                and confidence in ("high", "medium")
            )
            if authoritative:
                errors.append(mismatch)
            else:
                warnings.append(mismatch)
    return {
        "errors": errors,
        "warnings": warnings,
        "func_keys": sorted({str(e["func_key"]) for e in errors}),
    }


def event_declarations(functions: List[Dict[str, Any]]) -> List[str]:
    """Generate event declarations from TAC LOG signatures and topic counts."""
    max_indexed: Dict[str, Tuple[str, int]] = {}
    for func in functions:
        logs = func.get("event_logs") or []
        if isinstance(logs, str):
            import json
            try:
                logs = json.loads(logs)
            except ValueError:
                logs = []
        for log in logs if isinstance(logs, list) else []:
            sig = str(log.get("signature") or "").strip()
            parsed = parse_signature(sig)
            if not parsed:
                continue
            op = str(log.get("op") or "").upper()
            if not re.match(r"^LOG[0-4]$", op):
                continue
            topics = int(op[-1])
            indexed = max(0, min(len(parsed[1]), topics - 1))
            if sig not in max_indexed or indexed > max_indexed[sig][1]:
                max_indexed[sig] = (sig, indexed)

    declarations: List[str] = []
    seen = set()
    for sig, (_, indexed) in sorted(max_indexed.items()):
        parsed = parse_signature(sig)
        if not parsed:
            continue
        name, args = parsed
        params = []
        for i, typ in enumerate(args):
            marker = " indexed" if i < indexed else ""
            params.append("%s%s _arg%d" % (typ, marker, i))
        decl = "event %s(%s);" % (name, ", ".join(params))
        if decl not in seen:
            seen.add(decl)
            declarations.append(decl)
    return declarations


def selector_coverage(functions: List[Dict[str, Any]], abi: Any,
                      route_selectors: List[str]) -> Dict[str, Any]:
    """Compare original public selectors with compiled/fallback coverage."""
    from packages.core.signature_utils import selector_from_abi_function

    original = []
    for f in functions:
        sel = str(f.get("selector") or "").lower()
        if f.get("is_public") and sel and sel != "0x00000000" and sel not in original:
            original.append(sel)

    named = []
    if isinstance(abi, list):
        for item in abi:
            sel = selector_from_abi_function(item)
            if sel and sel not in named:
                named.append(sel)

    routes = []
    for sel in route_selectors or []:
        s = str(sel or "").lower()
        if s and s != "0x00000000" and s not in routes:
            routes.append(s)

    covered = set(named) | set(routes)
    missing = [s for s in original if s not in covered]
    missing_keys = sorted({
        str(f.get("func_key")) for f in functions
        if f.get("is_public") and str(f.get("selector") or "").lower() in missing
    })
    return {
        "original": original,
        "named": named,
        "fallback": routes,
        "missing": missing,
        "missing_func_keys": missing_keys,
    }
