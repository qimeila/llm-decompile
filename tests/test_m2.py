from __future__ import annotations

import shutil

import pytest

from apps.worker.stages.trace import direct_candidates, internal_candidates
from packages.core.llm import extract_code
from packages.core.prompts import build_function_prompt, function_label
from packages.core.tenderly import summarize


def test_tenderly_summarize():
    raw = {
        "block_number": 123,
        "call_trace": {
            "call_type": "CALL", "from": "0xaaa", "to": "0xcontract",
            "input": "0xa9059cbb" + "00" * 16,
            "calls": [
                {"call_type": "SLOAD", "address": "0xcontract",
                 "storage_address": "0xcontract",
                 "storage_slot": ["0x01"], "storage_value_original": ["0x00"]},
                {"call_type": "SSTORE", "address": "0xcontract",
                 "storage_address": "0xcontract",
                 "storage_slot": ["0x02"], "storage_value_original": ["0x00"],
                 "storage_value_dirty": ["0x05"]},
            ],
        },
    }
    s = summarize(raw, "0xcontract")
    assert s["selector"] == "0xa9059cbb"
    assert len(s["storage"]) == 2
    slots = {r["slot"]: r for r in s["storage"]}
    assert slots["0x02"]["dirty"] == ["0x05"]


def test_direct_candidates_filter_and_group():
    txs = [
        {"hash": "0x1", "to": "0xabc", "isError": "0", "txreceipt_status": "1",
         "methodId": "0xaaaaaaaa", "input": "0xaaaaaaaa"},
        {"hash": "0x2", "to": "0xabc", "isError": "1", "txreceipt_status": "0",
         "methodId": "0xbbbbbbbb", "input": "0xbbbbbbbb"},
        {"hash": "0x3", "to": "0xdef", "isError": "0", "txreceipt_status": "1",
         "methodId": "0xcccccccc", "input": "0xcccccccc"},
        {"hash": "0x4", "to": "0xabc", "isError": "0", "txreceipt_status": "1",
         "methodId": "0xbbbbbbbb", "input": "0xbbbbbbbb"},
    ]
    by = direct_candidates(txs, "0xabc")
    assert {t["hash"] for t in by["0xaaaaaaaa"]} == {"0x1"}
    assert {t["hash"] for t in by["0xbbbbbbbb"]} == {"0x4"}


def test_internal_candidates_dedup():
    txs = [
        {"hash": "0xh1", "to": "0xABC", "isError": "0"},
        {"hash": "0xh1", "to": "0xabc", "isError": "0"},
        {"hash": "0xh2", "to": "0xabc", "isError": "1"},
        {"hash": "0xh3", "to": "0xother", "isError": "0"},
    ]
    got = internal_candidates(txs, "0xabc")
    assert [t["hash"] for t in got] == ["0xh1"]


def test_extract_code():
    assert extract_code("```solidity\nfunction f() public {}\n```") == "function f() public {}"
    assert extract_code("function f() public {}") == "function f() public {}"


def test_function_label():
    assert function_label({"func_key": "0x57", "name": "set(uint256)"}) == "set(uint256)"
    assert function_label({"func_key": "0x68c", "name": "0x68c"}) == "func_0x68c"


def test_build_function_prompt():
    func = {"func_key": "0x57", "name": "set(uint256)", "selector": "0x60fe47b1",
            "is_public": True, "tac_text": "block 0x57\n  0x57: STOP"}
    edges = [{"caller": "0x0", "callee": "0x57", "block": "0xfc"}]
    by_key = {"0x57": func, "0x0": {"func_key": "0x0", "name": "__function_selector__"}}
    traces = [{"tx_hash": "0x1", "block_number": 1, "selector": "0x60fe47b1",
               "summary": {"storage": [{"slot": "0x0", "original": ["0x1"], "dirty": ["0x2"]}],
                           "calls": []}}]
    prompt = build_function_prompt(func, edges, by_key, traces)
    assert "set(uint256)" in prompt
    assert "0x60fe47b1" in prompt
    assert "slot 0x0" in prompt
    assert "block 0x57" in prompt


@pytest.mark.skipif(shutil.which("solc") is None, reason="solc not installed")
def test_solc_compile_source():
    from packages.core.solc import compile_source

    ok = compile_source("// SPDX-License-Identifier: MIT\npragma solidity ^0.8.24;\ncontract A { function f() public {} }")
    assert ok["ok"] is True
    bad = compile_source("// SPDX-License-Identifier: MIT\npragma solidity ^0.8.24;\ncontract A { function f() public { undefined_thing(); } }")
    assert bad["ok"] is False
    assert bad["errors"]


def test_collect_signatures():
    from apps.worker.stages.aggregate import collect_signatures

    sigs = collect_signatures({
        "a": "function foo(uint256 a, address b) public {}",
        "b": "function bar() internal {}",
    })
    assert "foo(uint256 a, address b)" in sigs
    assert "bar()" in sigs


def test_validation_rejects_nonpayable_and_empty():
    from packages.core.validation import validate_function_source

    assert validate_function_source("") == ["empty source"]
    errs = validate_function_source(
        "function f() public nonpayable returns (uint256) { return 1; }"
    )
    assert any("nonpayable" in e for e in errs)
    assert validate_function_source(
        "function f() public view returns (uint256) { return 1; }"
    ) == []


def test_validation_ignores_keywords_in_comments():
    from packages.core.validation import validate_function_source
    assert validate_function_source(
        "// ABI says nonpayable but this is only a comment\n"
        "function f() public { /* nonpayable */ return; }"
    ) == []


def test_affected_keys_converts_utf8_byte_offsets():
    from apps.worker.stages.aggregate import affected_keys

    source = "// 中文注释\nfunction a() public nonpayable {}\n// 中文\nfunction b() public {}"
    a_start = source.index("function a")
    b_start = source.index("function b")
    spans = {"a": (a_start, source.index("function b") - 1),
             "b": (b_start, len(source))}
    # solc reports UTF-8 byte offset for the nonpayable keyword.
    byte_start = len(source[:source.index("nonpayable")].encode("utf-8"))
    assert affected_keys([{"start": byte_start}], spans, source) == ["a"]


def test_aggregate_header_has_tload_tstore_helpers():
    from apps.worker.stages.aggregate import HEADER
    assert "function _tload(uint256 slot)" in HEADER
    assert "function _tstore(uint256 slot, uint256 value)" in HEADER
    assert "tload(slot)" in HEADER
    assert "tstore(slot, value)" in HEADER


def test_validation_allows_unknown_loads_only_in_assembly_not_function_call():
    from packages.core.validation import validate_function_source
    assert validate_function_source(
        "function f() public { uint256 x = _tload(1); _tstore(1, x); }"
    ) == []


def test_llm_gateway_omits_max_tokens_by_default(monkeypatch):
    from packages.core import llm as llm_mod

    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [], "usage": {}}

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["payload"] = json
        return _Resp()

    monkeypatch.setattr(llm_mod.httpx, "post", _fake_post)

    class _Settings:
        llm_url = "https://example.invalid/"
        llm_api_key = "k"
        llm_model = "m"
        llm_efficiency = ""

    gw = llm_mod.LlmGateway(_Settings())
    gw.chat([{"role": "user", "content": "hi"}])
    assert "max_tokens" not in captured["payload"]

    gw.chat([{"role": "user", "content": "hi"}], max_tokens=123)
    assert captured["payload"]["max_tokens"] == 123


def test_solc_via_ir_fallback(monkeypatch):
    from packages.core import solc as solc_mod

    calls = []

    def _fake_once(source, filename, timeout, contract_name, via_ir):
        calls.append(via_ir)
        if not via_ir:
            return {"ok": False, "errors": [{"message": "Compiler error: Stack too deep."}],
                    "abi": None, "bytecode": None, "deployed_bytecode": None}
        return {"ok": True, "errors": [], "abi": [], "bytecode": "", "deployed_bytecode": ""}

    monkeypatch.setattr(solc_mod, "_compile_once", _fake_once)
    res = solc_mod.compile_source("contract A {}")
    assert res["ok"] is True
    assert res["via_ir"] is True
    assert calls == [False, True]


def test_failed_function_keys():
    from apps.worker.stages.aggregate import failed_function_keys

    rows = [
        {"func_key": "0x1", "source": "function a() public {}"},
        {"func_key": "0x2", "source": "", "error": None},
        {"func_key": "0x3", "source": "function c() public {}", "error": "truncated"},
    ]
    assert failed_function_keys(rows) == ["0x2", "0x3"]
