from __future__ import annotations

import pytest

from apps.api.views import build_task_response
from packages.core.config import ALCHEMY_NETWORKS, resolve_database_url
from packages.core.keccak import hex_to_bytes, keccak256_hex


def test_keccak_empty():
    assert keccak256_hex(b"") == "0xc5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"


def test_keccak_hello():
    assert keccak256_hex(b"hello") == "0x1c8aff950685c2ed4bc3174f3472287b56d9517b9c948127319a09a7a36deac8"


def test_hex_to_bytes():
    assert hex_to_bytes("0x6001600055") == b"\x60\x01\x60\x00\x55"
    assert hex_to_bytes("0x0") == b"\x00"


def test_address_validation():
    from apps.api.main import normalize_address

    assert normalize_address("0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2") == \
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"

    with pytest.raises(ValueError):
        normalize_address("0x123")

    with pytest.raises(ValueError):
        normalize_address("not-an-address")


def test_task_id_deterministic():
    from packages.core.db import Database

    assert Database.task_id(1, "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2") == \
        "1:0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"


def test_supported_chains():
    assert 1 in ALCHEMY_NETWORKS
    assert ALCHEMY_NETWORKS[1] == "eth-mainnet"


def test_resolve_database_url_rewrites_pooler():
    url = resolve_database_url(
        "postgresql://postgres:secret@db.wntwymalumnuhxwyykyk.supabase.co:5432/postgres",
        "aws-1-eu-west-1.pooler.supabase.com",
    )
    assert "host=aws-1-eu-west-1.pooler.supabase.com" in url
    assert "user=postgres.wntwymalumnuhxwyykyk" in url
    assert "dbname=postgres" in url
    assert "sslmode=require" in url


def test_build_task_response_pending():
    task = {"id": "t1", "chain_id": 1, "address": "0xabc",
            "status": "running", "stage": "fetch_bytecode", "progress": 5}
    out = build_task_response(task)
    assert out["status"] == "pending"
    assert out["stage"] == "fetch_bytecode"
    assert out["progress"] == 5


def test_build_task_response_done_without_result():
    task = {"id": "t1", "chain_id": 1, "address": "0xabc", "status": "done",
            "stage": "fetch_bytecode", "progress": 100, "code_hash": "0xdead"}
    out = build_task_response(task, None, {"size": 243})
    assert out["status"] == "done"
    assert out["source"] is None
    assert out["bytecode_size"] == 243
    assert out["code_hash"] == "0xdead"


def test_build_task_response_done_with_result():
    task = {"id": "t1", "chain_id": 1, "address": "0xabc", "status": "done",
            "stage": "validate", "progress": 100, "code_hash": "0xdead"}
    result = {"contract_name": "Test", "source": "pragma solidity ^0.8.24;",
              "compiled": True, "confidence": 0.82, "validation": {"passed": 3, "total": 5}}
    out = build_task_response(task, result, {"size": 243})
    assert out["status"] == "done"
    assert out["source"].startswith("pragma")
    assert out["compiled"] is True
    assert out["confidence"] == 0.82


def test_build_task_response_failed():
    task = {"id": "t1", "chain_id": 1, "address": "0xabc", "status": "failed",
            "error": {"code": "NO_CODE", "message": "address has no bytecode"}}
    out = build_task_response(task)
    assert out["status"] == "failed"
    assert out["error"]["code"] == "NO_CODE"
