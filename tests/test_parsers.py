from pathlib import Path

from packages.core.parsers.gigahorse import normalize_selector, parse, signature_args
from packages.core.parsers.heimdall import parse_abi

FIX = Path(__file__).parent / "fixtures"


def test_normalize_selector():
    assert normalize_selector("0x60fe47b1") == "0x60fe47b1"
    assert normalize_selector("0xc55699c") == "0x0c55699c"
    assert normalize_selector(None) is None


def test_signature_args():
    assert signature_args("set(uint256)") == ["uint256"]
    assert signature_args("get()") == []
    assert signature_args("foo(uint256,(address,bool))") == ["uint256", "(address,bool)"]


def test_parse_gigahorse_fixture():
    result = parse(FIX / "gigahorse")
    funcs = {f["func_key"]: f for f in result["functions"]}
    assert set(funcs) == {"0x0", "0x3a", "0x3e", "0x57", "0x68"}
    assert funcs["0x57"]["name"] == "set(uint256)"
    assert funcs["0x57"]["selector"] == "0x60fe47b1"
    assert funcs["0x57"]["is_public"] is True
    assert funcs["0x57"]["statements"]
    assert funcs["0x0"]["name"] == "__function_selector__"

    edges = {(e["caller"], e["callee"]) for e in result["call_edges"]}
    assert ("0x0", "0x57") in edges
    assert ("0x0", "0x68") in edges

    sigs = {s["selector"]: s for s in result["signatures"]}
    assert sigs["0x60fe47b1"]["signature"] == "set(uint256)"
    assert sigs["0x60fe47b1"]["args"] == ["uint256"]


def test_parse_heimdall_abi():
    rows = parse_abi(FIX / "heimdall" / "abi.json")
    by_sel = {r["selector"]: r for r in rows}
    assert by_sel["0x60fe47b1"]["args"] == ["uint256"]
    assert by_sel["0x60fe47b1"]["signature"] is None
    assert by_sel["0x60fe47b1"]["outputs"] == []
    assert by_sel["0x60fe47b1"]["state_mutability"] == "payable"
    assert "0x0c55699c" in by_sel
