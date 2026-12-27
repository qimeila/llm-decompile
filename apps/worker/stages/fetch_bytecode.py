"""Stage 1: fetch runtime bytecode from Alchemy and store by code_hash."""
from __future__ import annotations

from typing import Any, Dict

from packages.core.db import Database
from packages.core.keccak import hex_to_bytes, keccak256_hex
from packages.core.rpc import AlchemyClient

STAGE = "fetch_bytecode"


class NoCodeError(Exception):
    pass


def run_fetch_bytecode(db: Database, rpc: AlchemyClient, task: Dict[str, Any]) -> str:
    """Run the stage; returns code_hash. Raises NoCodeError if address has no code."""
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 5)
    db.add_event(task_id, STAGE, "info", "fetching bytecode from Alchemy")

    code = rpc.get_code(task["chain_id"], task["address"])
    if not code or code.lower() == "0x":
        raise NoCodeError("address has no bytecode: %s" % task["address"])

    code_bytes = hex_to_bytes(code)
    code_hash = keccak256_hex(code_bytes)
    size = len(code_bytes)

    db.save_bytecode(code_hash, task["chain_id"], task["address"], code, size)
    db.set_code_hash(task_id, code_hash)
    db.update_stage(task_id, STAGE, 10)
    db.add_event(task_id, STAGE, "info",
                 "bytecode fetched: %d bytes, code_hash=%s" % (size, code_hash))
    return code_hash
