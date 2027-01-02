from __future__ import annotations

from packages.core.dispatch import event_declarations
from packages.core.event_resolver import choose_event_signature, lookup_openchain_events
from packages.core.keccak import keccak256_hex
from packages.core.signature_utils import normalize_topic


def test_normalize_topic_pads_leading_zero():
    short = "0x5af21d7340bf49fde03a32c3bcc785015c94acd83531fc6dfbfb93a24c364ca"
    full = "0x05af21d7340bf49fde03a32c3bcc785015c94acd83531fc6dfbfb93a24c364ca"
    assert normalize_topic(short) == full
    assert normalize_topic(full) == full
    assert normalize_topic("0x1234") is None or len(normalize_topic("0x1234")) == 66


def test_choose_event_signature_verifies_topic_hash():
    topic = keccak256_hex(b"ETHRecovered(address,uint256)")
    result = choose_event_signature(topic, [
        {"name": "ETHRecovered(address,uint256)", "hasVerifiedContract": True},
        {"name": "WrongEvent(address,uint256)"},
    ], topic_count=2)
    assert result["status"] == "resolved"
    assert result["signature"] == "ETHRecovered(address,uint256)"


def test_choose_event_signature_rejects_wrong_hash():
    topic = keccak256_hex(b"ETHRecovered(address,uint256)")
    result = choose_event_signature(topic, [{"name": "WrongEvent(address,uint256)"}],
                                    topic_count=2)
    assert result["status"] == "unresolved"
    assert result["signature"] is None


def test_choose_event_signature_marks_ambiguous(monkeypatch):
    import packages.core.event_resolver as resolver

    monkeypatch.setattr(resolver, "keccak256_hex", lambda data: "0x" + "aa" * 32)
    topic = "0x" + "aa" * 32
    result = resolver.choose_event_signature(topic, [
        {"name": "EventA(address)"}, {"name": "EventB(address)"},
    ], topic_count=2)
    assert result["status"] == "ambiguous"
    assert result["signature"] is None


def test_event_declarations_include_resolved_ethrecovered():
    funcs = [{
        "event_logs": [{
            "op": "LOG2",
            "topic0": keccak256_hex(b"ETHRecovered(address,uint256)"),
            "signature": "ETHRecovered(address,uint256)",
        }],
    }]
    decls = event_declarations(funcs)
    assert "event ETHRecovered(address indexed _arg0, uint256 _arg1);" in decls


def test_lookup_openchain_events_uses_event_parameter(monkeypatch):
    import packages.core.event_resolver as resolver

    captured = {}
    topic = keccak256_hex(b"Foo(uint256)")

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"result": {"event": {
                topic: [{"name": "Foo(uint256)", "hasVerifiedContract": True}],
            }}}

    def fake_get(url, params=None, timeout=None):
        captured["params"] = params
        return _Resp()

    monkeypatch.setattr(resolver.httpx, "get", fake_get)
    out = lookup_openchain_events([topic])
    assert captured["params"]["event"] == topic
    assert out[topic][0]["signature"] == "Foo(uint256)"
