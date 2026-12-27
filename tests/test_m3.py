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
