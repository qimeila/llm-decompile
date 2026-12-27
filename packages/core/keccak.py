"""Keccak-256 helpers (Ethereum flavor, not hashlib.sha3_256)."""
from __future__ import annotations

from Crypto.Hash import keccak as _keccak


def keccak256(data: bytes) -> bytes:
    h = _keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def keccak256_hex(data: bytes) -> str:
    return "0x" + keccak256(data).hex()


def hex_to_bytes(value: str) -> bytes:
    v = value.strip()
    if v.startswith("0x") or v.startswith("0X"):
        v = v[2:]
    if len(v) % 2:
        v = "0" + v
    return bytes.fromhex(v)
