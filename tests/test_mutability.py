from __future__ import annotations

from packages.core.mutability import infer_all_mutabilities


def _guard(*ops: str):
    return [
        {"op": "CALLVALUE"}, {"op": "ISZERO"},
        {"op": "JUMPI"}, {"op": "REVERT"},
        *[{"op": op} for op in ops],
    ]


def test_infers_pure_view_nonpayable_payable_and_internal_helpers():
    functions = [
        {"func_key": "0x1", "name": "name()", "selector": "0x06fdde03",
         "is_public": True, "tac": _guard("CONST")},
        {"func_key": "0x2", "name": "balanceOf(address)", "selector": "0x70a08231",
         "is_public": True, "tac": _guard("SLOAD")},
        {"func_key": "0x3", "name": "transfer(address,uint256)", "selector": "0xa9059cbb",
         "is_public": True, "tac": _guard("SSTORE")},
        {"func_key": "0x4", "name": "upgradeToAndCall(address,bytes)",
         "selector": "0x4f1ef286", "is_public": True, "tac": [{"op": "SSTORE"}]},
        {"func_key": "0x5", "name": "helper()", "is_public": False,
         "tac": [{"op": "SSTORE"}]},
        {"func_key": "0x6", "name": "pureHelper()", "is_public": False,
         "tac": [{"op": "CONST"}]},
    ]
    result = infer_all_mutabilities(functions, [])
    assert result["0x1"]["state_mutability"] == "pure"
    assert result["0x2"]["state_mutability"] == "view"
    assert result["0x3"]["state_mutability"] == "nonpayable"
    assert result["0x4"]["state_mutability"] == "payable"
    assert result["0x5"]["state_mutability"] == "nonpayable"
    assert result["0x6"]["state_mutability"] == "pure"


def test_callgraph_propagates_reads_and_writes():
    functions = [
        {"func_key": "0x10", "name": "callerWrite()", "selector": "0xaaaaaaaa",
         "is_public": True, "tac": _guard()},
        {"func_key": "0x11", "name": "callerRead()", "selector": "0xbbbbbbbb",
         "is_public": True, "tac": _guard()},
        {"func_key": "0x12", "name": "writer()", "is_public": False,
         "tac": [{"op": "SSTORE"}]},
        {"func_key": "0x13", "name": "reader()", "is_public": False,
         "tac": [{"op": "SLOAD"}]},
    ]
    edges = [
        {"caller": "0x10", "callee": "0x12"},
        {"caller": "0x11", "callee": "0x13"},
    ]
    result = infer_all_mutabilities(functions, edges)
    assert result["0x10"]["state_mutability"] == "nonpayable"
    assert result["0x10"]["source"] == "static_tac"
    assert any("callgraph_write:0x12" in e for e in result["0x10"]["evidence"])
    assert result["0x11"]["state_mutability"] == "view"
    assert any("callgraph_read:0x13" in e for e in result["0x11"]["evidence"])


def test_trace_nonzero_value_overrides_static_callvalue_guard():
    func = {
        "func_key": "0x20", "name": "maybePayable()", "selector": "0xcccccccc",
        "is_public": True, "tac": _guard("SSTORE"),
    }
    traces = [{
        "selector": "0xcccccccc",
        "summary": {"calls": [{"selector": "0xcccccccc", "value": "0x1"}]},
    }]
    result = infer_all_mutabilities([func], [], traces)["0x20"]
    assert result["state_mutability"] == "payable"
    assert result["source"] == "trace+static_tac"
    assert "trace_nonzero_value" in result["evidence"]
    assert result["confidence"] == "high"


def test_receive_is_always_payable():
    func = {
        "func_key": "0x30", "name": "receive()", "selector": None,
        "is_public": True, "tac": _guard(),
    }
    result = infer_all_mutabilities([func], [])["0x30"]
    assert result["state_mutability"] == "payable"
    assert "receive_is_payable" in result["evidence"]
