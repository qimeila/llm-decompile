from __future__ import annotations

from apps.worker.stages.validate import selector_coverage_summary
from packages.core.generation import normalize_generated_function, validate_generated_function
from packages.core.parsers.gigahorse import parse
from packages.core.replay import compare
from packages.core.signature_utils import parameter_name


def test_parameter_name():
    assert parameter_name("address payable recipient") == "recipient"
    assert parameter_name("uint256[] memory values") == "values"
    assert parameter_name("bytes32") is None


def test_normalize_public_header_and_role_inversion():
    func = {
        "func_key": "0x537",
        "name": "recoverETH(address,uint256)",
        "selector": "0x3e0c0629",
        "is_public": True,
        "param_types": ["address", "uint256"],
        "output_types": [],
        "state_mutability": "nonpayable",
    }
    source = '''function recoverETH(address to, uint256 amount) public payable {
        (bool ok, bytes memory ret) = checker.staticcall(
            abi.encodeWithSelector(bytes4(0x563bc5e1), msg.sender)
        );
        if (ok) {
            assembly { revert(add(ret, 0x20), mload(ret)) }
        }
    }'''
    out, header, errors = normalize_generated_function(source, func)
    assert errors == []
    assert header == "function recoverETH(address to, uint256 amount) public"
    assert "payable" not in header
    assert "if (!ok)" in out
    assert "if (ok)" not in out


def test_normalize_public_name_from_abi_metadata():
    func = {
        "func_key": "0x388",
        "name": "approve(address,uint256)",
        "selector": "0x095ea7b3",
        "is_public": True,
        "param_types": ["address", "uint256"],
        "output_types": ["bool"],
        "state_mutability": "nonpayable",
    }
    source = "function wrong(address spender, uint256 amount) public payable returns (bool) { return true; }"
    out, header, errors = normalize_generated_function(source, func)
    assert errors == []
    assert header == "function approve(address spender, uint256 amount) public returns (bool)"
    assert out.startswith("function approve(address spender, uint256 amount) public returns (bool)")


def test_normalize_removes_echoed_nonpayable_keyword():
    func = {
        "func_key": "0x1",
        "name": "f()",
        "selector": "0x00000000",
        "is_public": True,
        "param_types": [],
        "output_types": [],
        "state_mutability": "nonpayable",
    }
    source = "function f() public nonpayable { return; }"
    out, header, errors = normalize_generated_function(source, func)
    assert errors == []
    assert header == "function f() public"
    assert "nonpayable" not in out


def test_event_logs_required_when_tac_has_logs():
    func = {"func_key": "0x57", "is_public": True, "event_logs": [{"op": "LOG1"}]}
    missing = validate_generated_function("function f() public {}", func)
    assert any("missing event logs" in e for e in missing)
    present = validate_generated_function("function f() public { emit E(); }", func)
    assert not any("missing event logs" in e for e in present)


def test_reentrancy_guard_release_check():
    func = {"func_key": "0x1", "is_public": False}
    bad = validate_generated_function(
        "function f() internal { if (block.chainid != 1) { _tload(1); } }", func
    )
    assert any("chainid" in e for e in bad)
    good = validate_generated_function(
        "function f() internal { if (block.chainid == 1) { _tload(1); _tstore(1, 0); } }",
        func,
    )
    assert good == []


def test_parse_gigahorse_event_logs():
    from pathlib import Path
    result = parse(Path(__file__).parent / "fixtures" / "gigahorse")
    func = {f["func_key"]: f for f in result["functions"]}["0x57"]
    assert func["event_logs"][0]["op"] == "LOG1"
    assert any(u["value"] == "0x20" for u in func["event_logs"][0]["uses"])


def test_compare_logs_mismatch_fails():
    b = {"output": "0x", "logs": [{"address": "0xa", "topics": ["0x1"], "data": "0x"}],
         "error": None}
    c = {"output": "0x", "logs": [], "error": None}
    result = compare(b, c, {}, {}, "0xa")
    assert result["logs_match"] is False
    assert result["passed"] is False
    assert result["diff"]["logs_equal"] is False


def test_selector_coverage_summary():
    functions = [
        {"func_key": "0x1", "selector": "0xaaaaaaaa", "is_public": True},
        {"func_key": "0x2", "selector": "0xbbbbbbbb", "is_public": True},
    ]
    runs = [{"selector": "0xaaaaaaaa", "passed": True, "skipped": False},
            {"selector": "0xbbbbbbbb", "passed": False, "skipped": False}]
    cov = selector_coverage_summary(functions, runs)
    assert cov["selector_coverage"] == 0.5
    assert cov["sample_pass_rate"] == 0.5
    assert cov["unvalidated_selectors"] == ["0xbbbbbbbb"]


def test_prompt_contains_callee_signature_and_event_logs():
    from packages.core.prompts import build_function_prompt

    func = {
        "func_key": "0x99f",
        "name": "0x99f",
        "is_public": False,
        "tac_text": "block 0x99f",
        "event_logs": [{"op": "LOG1", "uses": [{"var": "0x1", "value": "0xabc"}]}],
    }
    callee = {
        "func_key": "0x1f8f",
        "name": "0x1f8f",
        "is_public": False,
        "frozen_header": "function func_0x1f8f(uint256 amount, address to, address token) internal",
        "param_types": ["uint256", "address", "address"],
    }
    edges = [{"caller": "0x99f", "callee": "0x1f8f", "block": "0x1"}]
    prompt = build_function_prompt(func, edges, {"0x99f": func, "0x1f8f": callee}, [])
    assert "func_0x1f8f(uint256,address,address)" in prompt
    assert "[事件日志]" in prompt
    assert "LOG1" in prompt


def test_aggregate_rewrites_public_header_before_selector_routing():
    from apps.worker.stages.aggregate import build_contract_with_meta

    func = {
        "func_key": "0x388",
        "name": "approve(address,uint256)",
        "selector": "0x095ea7b3",
        "is_public": True,
        "param_types": ["address", "uint256"],
        "output_types": ["bool"],
        "state_mutability": "nonpayable",
    }
    source = "function wrong(address spender, uint256 amount) public payable returns (bool) { return true; }"
    text, spans, meta = build_contract_with_meta([func], {"0x388": source})
    assert "function approve(address spender, uint256 amount) public returns (bool)" in text
    assert "payable" not in text.split("function approve", 1)[1].split("{", 1)[0]
    assert meta["route_selectors"] == []


def test_llm_callee_first_order():
    from apps.worker.stages.llm import callee_first_order

    rows = [{"func_key": "caller"}, {"func_key": "callee"}]
    edges = [{"caller": "caller", "callee": "callee"}]
    assert [r["func_key"] for r in callee_first_order(rows, edges)] == ["callee", "caller"]


def test_abi_metadata_check():
    from packages.core.dispatch import abi_metadata_check

    func = {"func_key": "0x1", "selector": "0x313ce567", "is_public": True,
            "name": "decimals()", "param_types": [], "output_types": ["uint8"],
            "state_mutability": "pure"}
    abi = [{"type": "function", "name": "decimals", "inputs": [],
            "outputs": [{"type": "uint8"}], "stateMutability": "pure"}]
    assert abi_metadata_check([func], abi)["errors"] == []
    bad_abi = [{"type": "function", "name": "decimals", "inputs": [],
                "outputs": [{"type": "uint256"}], "stateMutability": "view"}]
    result = abi_metadata_check([func], bad_abi)
    assert result["errors"] == []
    assert {e["field"] for e in result["warnings"]} == {"outputs", "stateMutability"}


def test_abi_metadata_check_treats_inferred_mutability_mismatch_as_error():
    from packages.core.dispatch import abi_metadata_check

    func = {"func_key": "0x1", "selector": "0x313ce567", "is_public": True,
            "name": "decimals()", "param_types": [], "output_types": ["uint8"],
            "state_mutability": "pure", "mutability_source": "static_tac",
            "mutability_confidence": "high"}
    abi = [{"type": "function", "name": "decimals", "inputs": [],
            "outputs": [{"type": "uint8"}], "stateMutability": "view"}]
    result = abi_metadata_check([func], abi)
    assert {e["field"] for e in result["errors"]} == {"stateMutability"}
    assert result["func_keys"] == ["0x1"]


def test_aggregate_generates_event_declarations_from_tac():
    from apps.worker.stages.aggregate import build_contract_with_meta

    func = {
        "func_key": "0x1",
        "name": "transfer(address,uint256)",
        "selector": "0xa9059cbb",
        "is_public": True,
        "param_types": ["address", "uint256"],
        "output_types": ["bool"],
        "state_mutability": "nonpayable",
        "event_logs": [{"op": "LOG3", "signature": "Transfer(address,address,uint256)"}],
    }
    source = "function transfer(address to, uint256 amount) public returns (bool) { emit Transfer(msg.sender, to, amount); return true; }"
    text, _, meta = build_contract_with_meta([func], {"0x1": source})
    assert "event Transfer(address indexed _arg0, address indexed _arg1, uint256 _arg2);" in text
    assert meta["event_declarations"]


def test_inferred_mutability_rewrites_generated_header_and_removes_redundant_guard():
    func = {"func_key": "0x1", "name": "f()", "selector": "0x00000000",
            "is_public": True, "param_types": [], "output_types": [],
            "state_mutability": "pure", "mutability_source": "static_tac",
            "mutability_confidence": "high"}
    source = "function f() public payable { require(msg.value == 0); return; }"
    out, header, errors = normalize_generated_function(source, func)
    assert errors == []
    assert header == "function f() public pure"
    assert "payable" not in header
    assert "msg.value" not in out


def test_nonpayable_guard_strip_comment_is_valid():
    from packages.core.generation import strip_nonpayable_guards
    from packages.core.validation import validate_function_source

    out = strip_nonpayable_guards(
        "function f() public { require(msg.value == 0); return; }"
    )
    assert "nonpayable" not in out
    assert validate_function_source(out) == []


def test_nonpayable_assembly_guard_is_removed():
    from packages.core.generation import strip_nonpayable_guards
    from packages.core.validation import validate_function_source

    source = """function transferFrom(address from, address to, uint256 amount) public returns (bool) {
        if (msg.value != 0) {
            assembly {
                revert(0x00, 0x00)
            }
        }
        return true;
    }"""
    out = strip_nonpayable_guards(source)
    assert "msg.value" not in out
    assert "revert(0x00, 0x00)" not in out
    assert validate_function_source(out) == []


def test_reentrancy_template_applies_from_guard_slot_declaration():
    from packages.core.templates import apply_reentrancy_template

    source = """function f(uint256 x) public {
        uint256 guardSlot = 0x8000000000ab143c06;
        x = x + 1;
    }"""
    out, match = apply_reentrancy_template(source)
    assert match is not None
    assert "public nonReentrant" in out
    assert "guardSlot" in out


def test_reentrancy_template_replaces_inline_solady_guard():
    from packages.core.templates import apply_reentrancy_template

    source = '''function f(uint256 x) public {
        if (block.chainid == 1) {
            if (_tload(0x8000000000ab143c06) != 0) revert();
            _tstore(0x8000000000ab143c06, address());
        } else {
            if (_sload(0x8000000000ab143c06) == address()) revert();
            _sstore(0x8000000000ab143c06, address());
        }
        x = x + 1;
        if (block.chainid == 1) {
            _tstore(0x8000000000ab143c06, 0);
        } else {
            _sstore(0x8000000000ab143c06, 0x8000000000ab143c06);
        }
    }'''
    out, match = apply_reentrancy_template(source)
    assert match is not None
    assert match.template_id == "solady.reentrancy_guard_transient.v1"
    assert match.removed_blocks == 2
    assert "public nonReentrant" in out
    assert "_tload" not in out
    assert "x = x + 1;" in out


def test_aggregate_header_has_vendored_reentrancy_template():
    from apps.worker.stages.aggregate import HEADER

    assert "modifier nonReentrant()" in HEADER
    assert "0x8000000000ab143c06" in HEADER
    assert "tstore(s, 0)" in HEADER


def test_proxy_template_metadata():
    from packages.core.templates import proxy_template_info

    assert proxy_template_info({"is_proxy": True, "proxy_type": "eip1967"})["id"] == \
        "openzeppelin.erc1967_proxy.v4.7"
    assert proxy_template_info({"is_proxy": True, "proxy_type": "eip1167"})["id"] == \
        "eip1167.minimal_proxy.v1"
