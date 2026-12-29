"""Stage: Heimdall — 函数 selector + 参数类型原型（signature 骨架）。"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

from packages.core.db import Database
from packages.core.parsers.heimdall import parse_abi

log = logging.getLogger("llm-decompile.worker.heimdall")

STAGE = "heimdall"
HEIMDALL_BIN = "/usr/local/bin/heimdall"
TIMEOUT = 180


def run_heimdall(db: Database, task: Dict[str, Any], workdir: Path,
                 bytecode_hex: str, replace: bool = True) -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 20)
    db.add_event(task_id, STAGE, "info", "running heimdall decompile")

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    hex_path = workdir / "contract.hex"
    hex_path.write_text(bytecode_hex)

    out_dir = workdir / "heimdall"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    cmd = [HEIMDALL_BIN, "decompile", str(hex_path), "--skip-resolving",
           "-o", str(out_dir), "-n", "contract", "-t", "5000"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError("heimdall timeout after %ds" % TIMEOUT)

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-500:]
        raise RuntimeError("heimdall failed (rc=%d): %s" % (proc.returncode, tail))

    abi_path = out_dir / "contract-abi.json"
    rows = []
    if abi_path.exists():
        rows = [r for r in parse_abi(abi_path) if r.get("selector")]
    db.replace_signatures(task_id, "heimdall", rows, replace=replace)
    db.set_checkpoint(task_id, STAGE, 30)
    db.update_stage(task_id, STAGE, 30)
    db.add_event(task_id, STAGE, "info", "heimdall: %d signatures" % len(rows),
                 {"signatures": len(rows)})
    log.info("task %s: heimdall %d signatures", task_id, len(rows))
    return {"signatures": len(rows)}
