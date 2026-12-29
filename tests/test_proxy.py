from __future__ import annotations

from typing import Any, Dict, List, Optional

from apps.worker.stages.fetch_bytecode import run_fetch_bytecode
from packages.core.proxy import (
    EIP1967_BEACON_SLOT,
    EIP1967_IMPLEMENTATION_SLOT,
    EIP2535_FACET_ADDRESS_SELECTOR,
    EIP2535_FACET_ADDRESSES_SELECTOR,
    EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR,
    decode_minimal_proxy,
    detect_proxy,
    diamond_facet_address,
)


def _word_int(value: int) -> str:
    return "%064x" % value


def _word_address(address: str) -> str:
    return "00" * 12 + address.lower().removeprefix("0x")


def _word_bytes4(selector: str) -> str:
    return selector.lower().removeprefix("0x") + "00" * 28


def _address_array(addresses: List[str]) -> str:
    out = _word_int(32) + _word_int(len(addresses))
    out += "".join(_word_address(a) for a in addresses)
    return "0x" + out


def _bytes4_array(selectors: List[str]) -> str:
    out = _word_int(32) + _word_int(len(selectors))
    out += "".join(_word_bytes4(s) for s in selectors)
    return "0x" + out


class FakeRpc:
    def __init__(self, storage: Optional[Dict[str, str]] = None,
                 calls: Optional[Dict[tuple, str]] = None,
                 code: Optional[Dict[str, str]] = None):
        self.storage = {
            (str(k[0]).lower(), str(k[1]).lower()): v
            for k, v in (storage or {}).items()
        }
        self.calls = {(to.lower(), data.lower()): result
                      for (to, data), result in (calls or {}).items()}
        self.code = {k.lower(): v for k, v in (code or {}).items()}

    def call(self, chain_id: int, method: str, params: List[Any],
             retries: Optional[int] = None) -> Any:
        if method == "eth_getStorageAt":
            address, slot, _block = params
            return self.storage.get((address.lower(), slot.lower()), "0x" + _word_int(0))
        if method == "eth_call":
            req = params[0]
            key = (req["to"].lower(), req["data"].lower())
            if key in self.calls:
                return self.calls[key]
            return "0x"
        raise AssertionError("unexpected RPC method: %s" % method)

    def get_code(self, chain_id: int, address: str, block: str = "latest") -> str:
        return self.code.get(address.lower(), "0x")


class FakeDb:
    def __init__(self):
        self.stages = []
        self.events = []
        self.bytecodes = {}
        self.proxy_info = {}

    def update_stage(self, task_id: str, stage: str, progress: int) -> None:
        self.stages.append((task_id, stage, progress))

    def add_event(self, task_id: str, stage: str, level: str, message: str,
                  data: Any = None) -> None:
        self.events.append((task_id, stage, level, message, data))

    def save_bytecode(self, code_hash: str, chain_id: int, address: str,
                      bytecode: str, size: int, is_proxy: bool = False,
                      impl_address: Optional[str] = None,
                      beacon_address: Optional[str] = None,
                      proxy_type: Optional[str] = None,
                      proxy_targets: Optional[List[Dict[str, Any]]] = None) -> None:
        self.bytecodes[code_hash] = {
            "address": address, "size": size, "is_proxy": is_proxy,
            "impl_address": impl_address, "beacon_address": beacon_address,
            "proxy_type": proxy_type,
            "proxy_targets": proxy_targets or [],
        }

    def set_code_hash(self, task_id: str, code_hash: str) -> None:
        self.proxy_info["code_hash"] = code_hash

    def set_proxy_info(self, task_id: str, is_proxy: bool, proxy_type: Optional[str] = None,
                       implementation_address: Optional[str] = None,
                       beacon_address: Optional[str] = None,
                       proxy_targets: Optional[List[Dict[str, Any]]] = None,
                       analysis_code_hash: Optional[str] = None) -> None:
        self.proxy_info.update({
            "is_proxy": is_proxy,
            "proxy_type": proxy_type,
            "implementation_address": implementation_address,
            "beacon_address": beacon_address,
            "proxy_targets": proxy_targets or [],
            "analysis_code_hash": analysis_code_hash,
        })


def test_decode_eip1167_standard():
    impl = "0x1234567890abcdef1234567890abcdef12345678"
    code = "0x363d3d373d3d3d363d73" + impl[2:] + "5af43d82803e903d91602b57fd5bf3"
    assert decode_minimal_proxy(code) == (impl, "eip1167")


def test_decode_eip1167_vanity_z4():
    # EIP-1167 vanity example: 4 leading zero bytes are omitted and PUSH16
    # is used; the JUMPDEST address is reduced from 0x2b to 0x27.
    impl_tail = "bebebebebebebebebebebebebebebebe"
    code = "0x363d3d373d3d3d363d6f" + impl_tail + "5af43d82803e903d91602757fd5bf3"
    assert decode_minimal_proxy(code) == (
        "0x00000000" + impl_tail, "eip1167-vanity"
    )


def test_detect_eip1967_implementation():
    impl = "0x1111111111111111111111111111111111111111"
    contract = "0x2222222222222222222222222222222222222222"
    rpc = FakeRpc(storage={(contract, EIP1967_IMPLEMENTATION_SLOT): "0x" + _word_address(impl)})
    info = detect_proxy(rpc, 1, contract, "0x6000")
    assert info.is_proxy is True
    assert info.proxy_type == "eip1967"
    assert info.implementation_address == impl
    assert info.targets[0]["role"] == "implementation"


def test_detect_eip1967_beacon():
    beacon = "0x3333333333333333333333333333333333333333"
    impl = "0x4444444444444444444444444444444444444444"
    contract = "0x5555555555555555555555555555555555555555"
    rpc = FakeRpc(
        storage={(contract, EIP1967_BEACON_SLOT): "0x" + _word_address(beacon)},
        calls={(beacon, "0x5c60da1b"): "0x" + _word_address(impl)},
    )
    info = detect_proxy(rpc, 1, contract, "0x6000")
    assert info.proxy_type == "eip1967-beacon"
    assert info.beacon_address == beacon
    assert info.implementation_address == impl


def test_detect_eip2535_diamond_and_facet_address_lookup():
    contract = "0x6666666666666666666666666666666666666666"
    facet_a = "0x7777777777777777777777777777777777777777"
    facet_b = "0x8888888888888888888888888888888888888888"
    sel_a = "0xaaaaaaaa"
    sel_b = "0xbbbbbbbb"
    rpc = FakeRpc(calls={
        (contract, EIP2535_FACET_ADDRESSES_SELECTOR): _address_array([facet_a, facet_b]),
        (contract, EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR + _word_address(facet_a)):
            _bytes4_array([sel_a]),
        (contract, EIP2535_FACET_FUNCTION_SELECTORS_SELECTOR + _word_address(facet_b)):
            _bytes4_array([sel_b]),
        (contract, EIP2535_FACET_ADDRESS_SELECTOR + _word_bytes4(sel_a)):
            "0x" + _word_address(facet_a),
    })
    info = detect_proxy(rpc, 1, contract, "0x6000")
    assert info.proxy_type == "eip2535"
    assert len(info.facets) == 2
    assert info.facets[0]["selectors"] == [sel_a]
    assert info.facets[1]["selectors"] == [sel_b]
    assert diamond_facet_address(rpc, 1, contract, sel_a) == facet_a


def test_detect_non_proxy_falls_back_to_self():
    contract = "0x9999999999999999999999999999999999999999"
    rpc = FakeRpc()
    info = detect_proxy(rpc, 1, contract, "0x6000")
    assert info.is_proxy is False
    assert info.targets == [{"address": contract, "role": "self", "selectors": []}]


def test_fetch_stage_analyzes_implementation_for_eip1167():
    proxy = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    impl = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    proxy_code = "0x363d3d373d3d3d363d73" + impl[2:] + "5af43d82803e903d91602b57fd5bf3"
    impl_code = "0x6001600055"
    rpc = FakeRpc(code={proxy: proxy_code, impl: impl_code})
    db = FakeDb()
    task = {"id": "1:" + proxy, "chain_id": 1, "address": proxy}
    result = run_fetch_bytecode(db, rpc, task)
    assert result.is_proxy is True
    assert result.proxy_type == "eip1167"
    assert result.implementation_address == impl
    assert len(result.analysis_targets) == 1
    assert result.analysis_targets[0].address == impl
    assert result.analysis_targets[0].bytecode == impl_code
    assert result.analysis_targets[0].role == "implementation"
    assert db.proxy_info["is_proxy"] is True
    assert db.proxy_info["implementation_address"] == impl


def test_build_task_response_includes_proxy_metadata():
    from apps.api.views import build_task_response

    task = {
        "id": "1:0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "chain_id": 1,
        "address": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "status": "done",
        "stage": "validate",
        "progress": 100,
        "code_hash": "0xproxy",
        "is_proxy": True,
        "proxy_type": "eip1967",
        "implementation_address": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "proxy_targets": [{
            "address": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "role": "implementation",
        }],
    }
    body = build_task_response(
        task,
        {"source": "contract X {}", "compiled": True,
         "artifacts": {"proxy_source": "contract DecompiledProxy {}"}},
        None,
    )
    assert body["is_proxy"] is True
    assert body["proxy_type"] == "eip1967"
    assert body["implementation_address"].startswith("0xbbbb")
    assert body["proxy_targets"][0]["role"] == "implementation"
    assert body["proxy_source"] == "contract DecompiledProxy {}"


def test_checksum_and_render_proxy_sources():
    from packages.core.proxy import render_proxy_source, to_checksum_address

    assert to_checksum_address("0x5aaeb6053f3e94c9b9a09f33669435e7ef1beaed") == \
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    impl = "0x5d4aa78b08bc7c530e21bf7447988b1be7991322"
    source = render_proxy_source({
        "is_proxy": True, "proxy_type": "eip1967", "implementation_address": impl,
    })
    assert "contract DecompiledProxy" in source
    assert "0x5D4Aa78B08Bc7C530e21bf7447988b1Be7991322" in source
    assert "delegatecall" in source

    beacon_source = render_proxy_source({
        "is_proxy": True, "proxy_type": "eip1967-beacon",
        "beacon_address": "0x1111111111111111111111111111111111111111",
    })
    assert "interface IDecompiledBeacon" in beacon_source
    assert "implementation()" in beacon_source

    diamond_source = render_proxy_source({
        "is_proxy": True, "proxy_type": "eip2535",
        "resolved_targets": [
            {"address": "0x2222222222222222222222222222222222222222",
             "selectors": ["0xaaaaaaaa"]},
            {"address": "0x3333333333333333333333333333333333333333",
             "selectors": ["0xbbbbbbbb"]},
        ],
    })
    assert "contract DecompiledProxy" in diamond_source
    assert "selector == 0xaaaaaaaa" in diamond_source
    assert "selector == 0xbbbbbbbb" in diamond_source


def test_state_override_targets_use_implementation_and_facets():
    from apps.worker.stages.validate import state_override_targets

    normal = {"address": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
    assert state_override_targets(normal) == [normal["address"]]

    impl = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    proxy = {
        "address": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "is_proxy": True,
        "proxy_type": "eip1967",
        "implementation_address": impl,
    }
    assert state_override_targets(proxy) == [impl]

    facets = [
        {"address": "0xcccccccccccccccccccccccccccccccccccccccc"},
        {"address": "0xdddddddddddddddddddddddddddddddddddddddd"},
    ]
    diamond = {
        "address": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "is_proxy": True,
        "proxy_type": "eip2535",
        "proxy_targets": facets,
    }
    assert state_override_targets(diamond) == [f["address"] for f in facets]


def test_aggregate_appends_deterministic_proxy_source():
    from apps.worker.stages.aggregate import build_contract

    text, spans = build_contract(
        [{"func_key": "0x1", "name": "set(uint256)"}],
        {"0x1": "function set(uint256 x) public { _sstore(0, x); }"},
        proxy_source="// Fixed source template for eip1967 proxy.\ncontract DecompiledProxy {}",
    )
    assert "contract Decompiled {" in text
    assert "contract DecompiledProxy {}" in text
    assert text.index("contract Decompiled {") < text.index("contract DecompiledProxy {}")
    assert "0x1" in spans
