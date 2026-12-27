from __future__ import annotations

from apps.worker.stages.validate import pick_traces
from packages.core.replay import compare


def test_replay_compare_pass():
    b_call = {"output": "0x01", "logs": [], "error": None}
    c_call = {"output": "0x01", "logs": [], "error": None}
    b_pre = {"post": {"0xabc": {"storage": {"0x1": "0x2"}}}}
    c_pre = {"post": {"0xabc": {"storage": {"0x1": "0x2"}}}}
    r = compare(b_call, c_call, b_pre, c_pre, "0xabc")
    assert r["passed"] is True
    assert r["output_match"] is True
    assert r["storage_match"] is True
    assert r["error_match"] is True


def test_replay_compare_output_mismatch():
    b_call = {"output": "0x01", "logs": []}
    c_call = {"output": "0x00", "logs": []}
    r = compare(b_call, c_call, {}, {}, "0xabc")
    assert r["passed"] is False
    assert r["output_match"] is False


def test_replay_compare_storage_mismatch():
    b_pre = {"post": {"0xabc": {"storage": {"0x1": "0x2"}}}}
    c_pre = {"post": {"0xabc": {"storage": {"0x1": "0x3"}}}}
    r = compare({"output": "0x"}, {"output": "0x"}, b_pre, c_pre, "0xabc")
    assert r["storage_match"] is False
    assert r["passed"] is False


def test_replay_compare_error_mismatch():
    r = compare({"output": "0x", "error": None}, {"output": "0x", "error": "execution reverted"},
                {}, {}, "0xabc")
    assert r["error_match"] is False
    assert r["passed"] is False


def test_pick_traces_distinct_selectors():
    traces = [
        {"selector": "0x1", "tx_hash": "a"},
        {"selector": "0x1", "tx_hash": "b"},
        {"selector": "0x2", "tx_hash": "c"},
    ]
    picked = pick_traces(traces)
    assert [t["tx_hash"] for t in picked] == ["a", "c"]


def test_build_call_eip1559_no_gasprice():
    from packages.core.replay import build_call

    tx = {"from": "0xa", "to": "0xb", "gas": "0x1", "value": "0x0", "input": "0x",
          "gasPrice": "0x1", "maxFeePerGas": "0x2", "maxPriorityFeePerGas": "0x3",
          "nonce": "0x1", "type": "0x2"}
    call = build_call(tx)
    assert "gasPrice" not in call
    assert call["maxFeePerGas"] == "0x2"
    assert call["maxPriorityFeePerGas"] == "0x3"


def test_build_call_legacy_has_gasprice():
    from packages.core.replay import build_call

    tx = {"from": "0xa", "to": "0xb", "gas": "0x1", "value": "0x0", "input": "0x",
          "gasPrice": "0x1", "type": "0x0"}
    call = build_call(tx)
    assert call["gasPrice"] == "0x1"
    assert "maxFeePerGas" not in call


def test_repair_message_contains_diff():
    from apps.worker.stages.validate import repair_message

    msg = repair_message(
        {"tx_hash": "0xabc", "selector": "0xa9059cbb", "name": "transfer"},
        {"baseline_output": "0x01", "candidate_output": "0x00",
         "baseline_error": None, "candidate_error": None, "storage_equal": True},
        ["// func_0x68c\nfunction func_0x68c(...) {}"],
    )
    assert "0x01" in msg and "0x00" in msg
    assert "transfer" in msg
    assert "related" in msg.lower() or "相关函数" in msg
    assert "func_0x68c" in msg


def test_tenderly_summarize_internal_call_selector():
    from packages.core.tenderly import summarize

    raw = {
        "block_number": 1,
        "call_trace": {
            "call_type": "CALL", "from": "0xrouter", "to": "0xrouter",
            "input": "0x12345678", "calls": [
                {"call_type": "CALL", "address": "0xrouter", "from": "0xrouter",
                 "to": "0xcontract", "input": "0x095ea7b3" + "00" * 16},
            ],
        },
    }
    s = summarize(raw, "0xcontract")
    assert s["selector"] == "0x095ea7b3"
    assert s["selectors"] == ["0x095ea7b3"]


def test_adjust_fee_raises_max_fee():
    from packages.core.replay import adjust_fee

    call = {"maxFeePerGas": "0x100", "maxPriorityFeePerGas": "0x10"}
    adjust_fee(call, "0x100")  # base=256 -> need 512
    assert int(call["maxFeePerGas"], 16) >= 512
    assert int(call["maxPriorityFeePerGas"], 16) <= int(call["maxFeePerGas"], 16)


def test_adjust_fee_legacy_gas_price():
    from packages.core.replay import adjust_fee

    call = {"gasPrice": "0x10"}
    adjust_fee(call, "0x100")
    assert int(call["gasPrice"], 16) >= 512
