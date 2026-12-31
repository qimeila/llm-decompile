from __future__ import annotations

from apps.worker.stages.aggregate import build_contract_with_meta
from packages.core.dispatch import selector_coverage
from packages.core.signature_resolver import choose_signature
from packages.core.signature_utils import selector_from_signature


def test_selector_from_signature_known():
    assert selector_from_signature("approve(address,uint256)") == "0x095ea7b3"
    assert selector_from_signature("roleRegistry()") == "0x08c73259"
    assert selector_from_signature("set(uint)") == "0x60fe47b1"


def test_choose_signature_accepts_single_verified_candidate():
    out = choose_signature("0x08c73259", [{"name": "roleRegistry()"}], [])
    assert out["status"] == "resolved"
    assert out["signature"] == "roleRegistry()"


def test_choose_signature_marks_ambiguous(monkeypatch):
    import packages.core.signature_resolver as resolver

    def fake_candidate(selector, item):
        return {
            "signature": item["name"],
            "args": [],
            "has_verified_contract": False,
            "filtered": False,
        }

    monkeypatch.setattr(resolver, "_candidate_from_item", fake_candidate)
    out = resolver.choose_signature("0x08c73259", [{"name": "a()"}, {"name": "b()"}], [])
    assert out["status"] == "ambiguous"
    assert out["signature"] is None


def test_choose_signature_uses_heimdall_hint():
    # The invalid candidate is filtered before scoring; the one valid candidate
    # is accepted.  This also exercises the weak Heimdall arg hint path.
    out = choose_signature(
        "0x197dffe6",
        [{"name": "lastPauseTimestamp(address)"}, {"name": "notThis()"}],
        ["address"],
    )
    assert out["status"] == "resolved"
    assert out["signature"] == "lastPauseTimestamp(address)"


def test_build_contract_generates_fallback_for_selector_mismatch():
    functions = [
        {"func_key": "0x33d", "name": "0x08c73259", "selector": "0x08c73259",
         "is_public": True, "state_mutability": "view"},
        {"func_key": "0x3fa", "name": "0x197dffe6", "selector": "0x197dffe6",
         "is_public": True, "state_mutability": "view"},
        {"func_key": "0x388", "name": "approve(address,uint256)",
         "selector": "0x095ea7b3", "is_public": True,
         "state_mutability": "nonpayable"},
        {"func_key": "0x2e2", "name": "fallback()", "selector": "0x00000000",
         "is_public": True},
    ]
    sources = {
        "0x33d": "function func_0x33d() public payable returns (address) "
                 "{ return address(0x62247D29B4B9BECf4BB73E0c722cf6445cfC7cE9); }",
        "0x3fa": "function func_0x3fa(address a) public view returns (uint256) "
                 "{ return 1; }",
        "0x388": "function approve(address spender, uint256 amount) public returns (bool) "
                 "{ return true; }",
        "0x2e2": "fallback() external { revert(); }",
    }
    text, spans, meta = build_contract_with_meta(functions, sources)
    assert "if (msg.sig == 0x08c73259)" in text
    assert "if (msg.sig == 0x197dffe6)" in text
    assert "abi.decode(msg.data[4:], (address))" in text
    assert "uint256 _r0 = func_0x3fa(_a0);" in text
    assert "function func_0x33d() internal" in text
    assert "function approve(address spender, uint256 amount) public" in text
    assert "fallback() external payable {" in text
    assert "function _decompiled_fallback() internal" in text
    assert meta["route_selectors"] == ["0x08c73259", "0x197dffe6"]
    assert "0x33d" in spans


def test_selector_coverage_detects_missing_and_routes():
    functions = [
        {"func_key": "0x1", "selector": "0x095ea7b3", "is_public": True},
        {"func_key": "0x2", "selector": "0x08c73259", "is_public": True},
    ]
    abi = [{"type": "function", "name": "approve",
            "inputs": [{"type": "address"}, {"type": "uint256"}]}]
    cov = selector_coverage(functions, abi, ["0x08c73259"])
    assert cov["missing"] == []
    cov2 = selector_coverage(functions, abi, [])
    assert cov2["missing"] == ["0x08c73259"]
    assert cov2["missing_func_keys"] == ["0x2"]
