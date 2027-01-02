"""Proxy contract detection and target resolution.

Supported standards:
  * EIP-1167 minimal proxy, including the EIP-1167 vanity-address
    optimisation (leading zero bytes removed from the implementation
    address and encoded with a shorter PUSH instruction).
  * EIP-1967 implementation slot.
  * EIP-1967 beacon slot, resolving implementation() on the beacon.
  * EIP-2535 Diamond loupe (facetAddresses / facetFunctionSelectors) and
    facetAddress(bytes4) lookup.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

EIP1967_IMPLEMENTATION_SLOT = (
    "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
)
EIP1967_BEACON_SLOT = (
    "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
)
EIP1967_ADMIN_SLOT = (
    "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
)

EIP1967_BEACON_IMPLEMENTATION_SELECTOR = "0x5c60da1b"  # implementation()
EIP2535_FACET_ADDRESSES_SELECTOR = "0x52ef6b2c"  # facetAddresses()
EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR = "0xadfca15e"  # facetFunctionSelectors(address)
EIP2535_FACET_ADDRESS_SELECTOR = "0xcdffacc6"  # facetAddress(bytes4)

_EIP1167_PREFIX = bytes.fromhex("363d3d373d3d3d363d")
_EIP1167_SUFFIX_HEAD = bytes.fromhex("5af43d82803e903d91")
_EIP1167_SUFFIX_TAIL = bytes.fromhex("57fd5bf3")
_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_SELECTOR_RE = re.compile(r"^0x[0-9a-fA-F]{8}$")


@dataclass
class ProxyInfo:
    is_proxy: bool = False
    proxy_type: Optional[str] = None
    implementation_address: Optional[str] = None
    beacon_address: Optional[str] = None
    facets: List[Dict[str, Any]] = field(default_factory=list)
    targets: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "is_proxy": self.is_proxy,
            "proxy_type": self.proxy_type,
            "implementation_address": self.implementation_address,
            "beacon_address": self.beacon_address,
            "facets": self.facets,
            "targets": self.targets,
            "metadata": self.metadata,
            "errors": self.errors,
        }


def normalize_address(value: str) -> str:
    value = (value or "").strip().lower()
    if not _ADDRESS_RE.match(value):
        raise ValueError("invalid address: %s" % value)
    return value


def to_checksum_address(value: str) -> str:
    """Return an EIP-55 checksummed address for Solidity source literals."""
    address = normalize_address(value)[2:]
    from packages.core.keccak import keccak256
    digest = keccak256(address.encode("ascii")).hex()
    out = []
    for i, ch in enumerate(address):
        if ch.isalpha() and int(digest[i], 16) >= 8:
            out.append(ch.upper())
        else:
            out.append(ch)
    return "0x" + "".join(out)


def normalize_selector(value: str) -> str:
    value = (value or "").strip().lower()
    if value.startswith("0x") and len(value) < 10:
        value = "0x" + value[2:].zfill(8)
    if not _SELECTOR_RE.match(value):
        raise ValueError("invalid selector: %s" % value)
    return value


def _hex_bytes(value: str) -> bytes:
    raw = (value or "").strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    if len(raw) % 2:
        raw = "0" + raw
    return bytes.fromhex(raw)


def _word_bytes(value: Any) -> Optional[bytes]:
    if isinstance(value, (bytes, bytearray)):
        b = bytes(value)
    elif isinstance(value, str):
        raw = value.strip().lower()
        if raw.startswith("0x"):
            raw = raw[2:]
        if not raw:
            return None
        try:
            b = bytes.fromhex(raw)
        except ValueError:
            return None
    else:
        return None
    if not b:
        return None
    if len(b) < 32:
        b = b"\x00" * (32 - len(b)) + b
    return b[-32:]


def decode_abi_address(value: Any) -> Optional[str]:
    """Decode an ABI address word (or raw 32-byte storage word)."""
    word = _word_bytes(value)
    if word is None:
        return None
    addr_int = int.from_bytes(word[-20:], "big")
    if addr_int == 0:
        return None
    return "0x%040x" % addr_int


def decode_storage_address(value: Any) -> Optional[str]:
    return decode_abi_address(value)


def _decode_address_array(value: Any) -> List[str]:
    """Decode an ABI encoded address[] return value."""
    # Re-read the complete return payload, not just its first word.
    if not isinstance(value, str):
        return []
    raw = value.strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    try:
        data = bytes.fromhex(raw)
    except ValueError:
        return []
    if len(data) < 64:
        return []
    offset = int.from_bytes(data[:32], "big")
    if offset + 32 > len(data):
        return []
    count = int.from_bytes(data[offset : offset + 32], "big")
    if count > 4096:
        return []
    start = offset + 32
    if start + count * 32 > len(data):
        return []
    out: List[str] = []
    for i in range(count):
        addr = decode_abi_address(data[start + i * 32 : start + (i + 1) * 32])
        if addr:
            out.append(addr)
    return out


def _decode_bytes4_array(value: Any) -> List[str]:
    """Decode an ABI encoded bytes4[] return value."""
    if not isinstance(value, str):
        return []
    raw = value.strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    try:
        data = bytes.fromhex(raw)
    except ValueError:
        return []
    if len(data) < 64:
        return []
    offset = int.from_bytes(data[:32], "big")
    if offset + 32 > len(data):
        return []
    count = int.from_bytes(data[offset : offset + 32], "big")
    if count > 4096:
        return []
    start = offset + 32
    if start + count * 32 > len(data):
        return []
    out: List[str] = []
    for i in range(count):
        word = data[start + i * 32 : start + (i + 1) * 32]
        out.append("0x" + word[:4].hex())
    return out


def _abi_address(address: str) -> str:
    return "00" * 12 + normalize_address(address)[2:]


def _abi_bytes4(selector: str) -> str:
    selector = normalize_selector(selector)
    return selector[2:] + "00" * 28


def decode_minimal_proxy(bytecode: str) -> Optional[Tuple[str, str]]:
    """Decode EIP-1167 minimal proxy, including the vanity optimisation.

    Returns ``(implementation_address, variant)`` where variant is
    ``"eip1167"`` or ``"eip1167-vanity"``.
    """
    try:
        raw = _hex_bytes(bytecode)
    except ValueError:
        return None
    if len(raw) < 35 or len(raw) > 45:
        return None
    if raw[:9] != _EIP1167_PREFIX:
        return None
    opcode = raw[9]
    if opcode < 0x60 or opcode > 0x73:
        return None
    # PUSH1 is 0x60; PUSH20 is 0x73.  N is the number of non-zero
    # implementation address bytes kept in the proxy bytecode.
    n = opcode - 0x5f
    if n < 1 or n > 20:
        return None
    expected_len = 10 + n + 15
    if len(raw) != expected_len:
        return None
    suffix = raw[10 + n :]
    if suffix[:9] != _EIP1167_SUFFIX_HEAD or suffix[9] != 0x60:
        return None
    zero_bytes = 20 - n
    expected_jump = 0x2b - zero_bytes
    if suffix[10] != expected_jump or suffix[11:] != _EIP1167_SUFFIX_TAIL:
        return None
    impl_hex = ("00" * zero_bytes) + raw[10 : 10 + n].hex()
    if int(impl_hex, 16) == 0:
        return None
    return "0x" + impl_hex, ("eip1167-vanity" if zero_bytes else "eip1167")


def _rpc_call(rpc: Any, chain_id: int, method: str, params: List[Any],
              retries: Optional[int] = None) -> Any:
    if retries is None:
        return rpc.call(chain_id, method, params)
    try:
        return rpc.call(chain_id, method, params, retries=retries)
    except TypeError:
        # Keep compatibility with small fake RPC clients in tests/embedders.
        return rpc.call(chain_id, method, params)


def _eth_call(rpc: Any, chain_id: int, to: str, data: str,
              retries: int = 1) -> Optional[str]:
    result = _rpc_call(
        rpc,
        chain_id,
        "eth_call",
        [{"to": normalize_address(to), "data": data}, "latest"],
        retries=retries,
    )
    if not isinstance(result, str) or not result.startswith("0x"):
        return None
    return result


def _read_storage_address(rpc: Any, chain_id: int, address: str, slot: str) -> Optional[str]:
    result = _rpc_call(
        rpc,
        chain_id,
        "eth_getStorageAt",
        [normalize_address(address), slot, "latest"],
    )
    return decode_storage_address(result)


def _target(address: str, role: str, selectors: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    return {
        "address": normalize_address(address),
        "role": role,
        "selectors": [normalize_selector(s) for s in (selectors or [])],
    }


def diamond_facet_address(rpc: Any, chain_id: int, diamond: str, selector: str) -> Optional[str]:
    """Resolve a function selector through EIP-2535 facetAddress(bytes4)."""
    selector = normalize_selector(selector)
    data = EIP2535_FACET_ADDRESS_SELECTOR + _abi_bytes4(selector)
    try:
        result = _eth_call(rpc, chain_id, diamond, data, retries=1)
    except Exception:
        return None
    return decode_abi_address(result)


def _detect_diamond(rpc: Any, chain_id: int, address: str) -> Optional[ProxyInfo]:
    """Detect an EIP-2535 Diamond using the standard loupe functions."""
    try:
        result = _eth_call(rpc, chain_id, address, EIP2535_FACET_ADDRESSES_SELECTOR, retries=1)
    except Exception:
        return None
    if not result:
        return None
    facet_addresses = _decode_address_array(result)
    if not facet_addresses:
        return None
    # A random contract fallback can return arbitrary bytes.  Require the
    # loupe to expose at least one non-empty selector mapping before
    # classifying the contract as a Diamond.
    facet_addresses = list(dict.fromkeys(facet_addresses))
    probe_selectors: List[str] = []
    for facet in facet_addresses[:8]:
        try:
            call_data = EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR + _abi_address(facet)
            sel_result = _eth_call(rpc, chain_id, address, call_data, retries=1)
            probe_selectors.extend(_decode_bytes4_array(sel_result) if sel_result else [])
        except Exception:
            continue
    if not probe_selectors:
        return None
    facets: List[Dict[str, Any]] = []
    targets: List[Dict[str, Any]] = []
    errors: List[str] = []
    selector_cache: Dict[str, List[str]] = {}
    for facet in facet_addresses[:8]:
        selectors: List[str] = []
        try:
            call_data = EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR + _abi_address(facet)
            sel_result = _eth_call(rpc, chain_id, address, call_data, retries=1)
            selectors = _decode_bytes4_array(sel_result) if sel_result else []
        except Exception as exc:  # noqa: BLE001 - loupe is optional on some diamonds
            errors.append("facetFunctionSelectors(%s): %s" % (facet, str(exc)[:160]))
        selector_cache[facet] = selectors
    for facet in facet_addresses:
        selectors = selector_cache.get(facet)
        if selectors is None:
            selectors = []
            try:
                call_data = EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR + _abi_address(facet)
                sel_result = _eth_call(rpc, chain_id, address, call_data, retries=1)
                selectors = _decode_bytes4_array(sel_result) if sel_result else []
            except Exception as exc:  # noqa: BLE001
                errors.append("facetFunctionSelectors(%s): %s" % (facet, str(exc)[:160]))
        facets.append({"address": facet, "selectors": selectors})
        targets.append(_target(facet, "facet", selectors))
    return ProxyInfo(
        is_proxy=True,
        proxy_type="eip2535",
        facets=facets,
        targets=targets,
        metadata={"loupe": "facetAddresses/facetFunctionSelectors"},
        errors=errors,
    )


def detect_proxy(rpc: Any, chain_id: int, address: str, bytecode: str) -> ProxyInfo:
    """Detect a supported proxy and resolve its implementation/facet targets."""
    address = normalize_address(address)

    minimal = decode_minimal_proxy(bytecode)
    if minimal:
        impl, variant = minimal
        return ProxyInfo(
            is_proxy=True,
            proxy_type=variant,
            implementation_address=impl,
            targets=[_target(impl, "implementation")],
            metadata={"detector": "bytecode"},
        )

    # EIP-1967 direct implementation slot.
    try:
        impl = _read_storage_address(rpc, chain_id, address, EIP1967_IMPLEMENTATION_SLOT)
    except Exception as exc:  # noqa: BLE001
        impl = None
        storage_error = "eth_getStorageAt(implementation): %s" % str(exc)[:160]
    else:
        storage_error = None
    if impl:
        return ProxyInfo(
            is_proxy=True,
            proxy_type="eip1967",
            implementation_address=impl,
            targets=[_target(impl, "implementation")],
            metadata={"slot": EIP1967_IMPLEMENTATION_SLOT},
        )

    # EIP-1967 beacon proxy.
    errors: List[str] = []
    if storage_error:
        errors.append(storage_error)
    try:
        beacon = _read_storage_address(rpc, chain_id, address, EIP1967_BEACON_SLOT)
    except Exception as exc:  # noqa: BLE001
        beacon = None
        errors.append("eth_getStorageAt(beacon): %s" % str(exc)[:160])
    if beacon:
        try:
            result = _eth_call(rpc, chain_id, beacon, EIP1967_BEACON_IMPLEMENTATION_SELECTOR, retries=1)
            impl = decode_abi_address(result)
        except Exception as exc:  # noqa: BLE001
            impl = None
            errors.append("beacon implementation(): %s" % str(exc)[:160])
        if impl:
            return ProxyInfo(
                is_proxy=True,
                proxy_type="eip1967-beacon",
                implementation_address=impl,
                beacon_address=beacon,
                targets=[_target(impl, "implementation")],
                metadata={"implementation_slot": EIP1967_IMPLEMENTATION_SLOT,
                          "beacon_slot": EIP1967_BEACON_SLOT},
            )

    # EIP-2535 Diamond loupe.
    diamond = _detect_diamond(rpc, chain_id, address)
    if diamond:
        diamond.errors.extend(errors)
        return diamond

    return ProxyInfo(
        is_proxy=False,
        targets=[_target(address, "self")],
        errors=errors,
    )


def resolved_targets(info: ProxyInfo, original_address: str) -> List[Dict[str, Any]]:
    """Return analysis targets, falling back to the original address."""
    if info.targets:
        return list(info.targets)
    return [_target(original_address, "self")]


def _proxy_fallback_body(implementation_expr: str, indent: str = "        ") -> str:
    return (
        f"{indent}(bool ok, bytes memory ret) = {implementation_expr}.delegatecall(msg.data);\n"
        f"{indent}assembly {{\n"
        f"{indent}    switch ok\n"
        f"{indent}    case 0 {{ revert(add(ret, 0x20), mload(ret)) }}\n"
        f"{indent}    default {{ return(add(ret, 0x20), mload(ret)) }}\n"
        f"{indent}}}\n"
    )


def _render_single_impl_proxy(contract_name: str, proxy_type: str,
                              implementation_address: str) -> str:
    implementation_address = to_checksum_address(implementation_address)
    if proxy_type == "eip1967":
        # EIP-1967/UUPS proxies may be upgraded after deployment.  Read the
        # EIP-1967 implementation slot at runtime; the resolved address is kept
        # in a comment for human readability and is not treated as immutable.
        return f"""// Fixed vendored template for EIP-1967 proxy (runtime-equivalent to OpenZeppelin ERC1967Proxy).
// Implementation observed at extraction: {implementation_address}
contract {contract_name} {{
    bytes32 private constant _IMPLEMENTATION_SLOT =
        0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;

    fallback() external payable {{
        address implementation;
        assembly {{
            implementation := sload(_IMPLEMENTATION_SLOT)
        }}
        require(implementation.code.length > 0, "proxy implementation is not a contract");
        (bool ok, bytes memory ret) = implementation.delegatecall(msg.data);
        assembly {{
            switch ok
            case 0 {{ revert(add(ret, 0x20), mload(ret)) }}
            default {{ return(add(ret, 0x20), mload(ret)) }}
        }}
    }}
}}
"""
    return f"""// Fixed vendored template for {proxy_type} minimal proxy.
contract {contract_name} {{
    address private constant _IMPLEMENTATION = {implementation_address};

    fallback() external payable {{
{_proxy_fallback_body("_IMPLEMENTATION")}    }}
}}
"""


def _render_beacon_proxy(contract_name: str, beacon_address: str) -> str:
    beacon_address = to_checksum_address(beacon_address)
    return f"""// Fixed source template for EIP-1967 beacon proxy.
interface IDecompiledBeacon {{
    function implementation() external view returns (address);
}}

contract {contract_name} {{
    address private constant _BEACON = {beacon_address};

    fallback() external payable {{
        address implementation = IDecompiledBeacon(_BEACON).implementation();
        require(implementation.code.length > 0, "beacon implementation is not a contract");
        (bool ok, bytes memory ret) = implementation.delegatecall(msg.data);
        assembly {{
            switch ok
            case 0 {{ revert(add(ret, 0x20), mload(ret)) }}
            default {{ return(add(ret, 0x20), mload(ret)) }}
        }}
    }}
}}
"""


def _render_diamond_proxy(contract_name: str, facets: Sequence[Dict[str, Any]]) -> str:
    lines: List[str] = [
        "// Fixed source template for EIP-2535 Diamond proxy.",
        "contract %s {" % contract_name,
        "    fallback() external payable {",
        "        address facet;",
        "        bytes4 selector = msg.sig;",
    ]
    has_branch = False
    for facet in facets:
        if not isinstance(facet, dict):
            continue
        try:
            address = to_checksum_address(str(facet.get("address") or ""))
        except ValueError:
            continue
        selectors: List[str] = []
        for selector in facet.get("selectors") or []:
            try:
                selectors.append(normalize_selector(str(selector)))
            except ValueError:
                continue
        if not selectors:
            lines.append("        // facet %s has no selectors from loupe" % address)
            continue
        cond = " || ".join("selector == %s" % selector for selector in selectors)
        lines.append("        if (%s) {" % cond)
        lines.append("            facet = %s;" % address)
        lines.append("        }")
        has_branch = True
    if not has_branch:
        lines.append("        // no facet selector mapping was available")
    lines.extend([
        '        require(facet != address(0), "facet not found");',
        "        (bool ok, bytes memory ret) = facet.delegatecall(msg.data);",
        "        assembly {",
        "            switch ok",
        "            case 0 { revert(add(ret, 0x20), mload(ret)) }",
        "            default { return(add(ret, 0x20), mload(ret)) }",
        "        }",
        "    }",
        "}",
    ])
    return "\n".join(lines) + "\n"


def render_proxy_source(proxy_info: Optional[Dict[str, Any]],
                        contract_name: str = "DecompiledProxy") -> str:
    """Render a deterministic Solidity proxy source template.

    The generated proxy is a readability artifact; candidate validation still
    uses the decompiled implementation/facet runtime, not this template.
    """
    if not proxy_info or not proxy_info.get("is_proxy"):
        return ""
    proxy_type = str(proxy_info.get("proxy_type") or "").lower()
    if proxy_type in ("eip1167", "eip1167-vanity", "eip1967"):
        implementation = proxy_info.get("implementation_address")
        if not implementation:
            return ""
        return _render_single_impl_proxy(contract_name, proxy_type, str(implementation))
    if proxy_type == "eip1967-beacon":
        beacon = proxy_info.get("beacon_address")
        if not beacon:
            return ""
        return _render_beacon_proxy(contract_name, str(beacon))
    if proxy_type == "eip2535":
        facets = proxy_info.get("resolved_targets") or proxy_info.get("facets") or []
        return _render_diamond_proxy(contract_name, facets)
    return ""
