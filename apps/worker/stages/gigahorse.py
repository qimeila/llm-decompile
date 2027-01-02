"""Stage: Gigahorse — 按函数 TAC + 函数边界 + 调用边。"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any, Dict

from packages.core.db import Database
from packages.core.parsers.gigahorse import parse as parse_gigahorse

log = logging.getLogger("llm-decompile.worker.gigahorse")

STAGE = "gigahorse"
GIGAHORSE_RUN = "/usr/local/bin/gigahorse-run"
TIMEOUT = 900


def run_gigahorse(db: Database, task: Dict[str, Any], workdir: Path,
                  bytecode_hex: str, replace: bool = True,
                  key_prefix: str = "") -> Dict[str, Any]:
    task_id = str(task["id"])
    db.update_stage(task_id, STAGE, 30)
    db.add_event(task_id, STAGE, "info", "running gigahorse (docker)")

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    hex_path = workdir / "contract.hex"
    hex_path.write_text(bytecode_hex)

    cmd = [GIGAHORSE_RUN, str(workdir), "/work/contract.hex", "--restart"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError("gigahorse timeout after %ds" % TIMEOUT)

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise RuntimeError("gigahorse failed (rc=%d): %s" % (proc.returncode, tail))

    out_dir = workdir / ".temp" / "contract" / "out"
    if not out_dir.exists():
        raise RuntimeError("gigahorse output missing: %s" % out_dir)

    parsed = parse_gigahorse(out_dir)
    if key_prefix:
        for func in parsed["functions"]:
            func["func_key"] = key_prefix + str(func["func_key"])
        for edge in parsed["call_edges"]:
            edge["caller"] = key_prefix + str(edge["caller"])
            edge["callee"] = key_prefix + str(edge["callee"])
    db.replace_functions(task_id, parsed["functions"], replace=replace)
    db.replace_call_edges(task_id, parsed["call_edges"], replace=replace)
    db.replace_signatures(task_id, "gigahorse", parsed["signatures"], replace=replace)
    db.set_checkpoint(task_id, STAGE, 50)
    db.update_stage(task_id, STAGE, 50)
    event_logs = [log for func in parsed["functions"] for log in (func.get("event_logs") or [])]
    unresolved_events = sum(1 for log in event_logs if not log.get("signature"))
    db.add_event(task_id, STAGE, "info",
                 "gigahorse: %d functions, %d call edges, %d signatures, %d event logs (%d unresolved)" % (
                     len(parsed["functions"]), len(parsed["call_edges"]),
                     len(parsed["signatures"]), len(event_logs), unresolved_events),
                 {"functions": len(parsed["functions"]),
                  "call_edges": len(parsed["call_edges"]),
                  "signatures": len(parsed["signatures"]),
                  "event_logs": len(event_logs),
                  "event_logs_unresolved": unresolved_events})
    log.info("task %s: gigahorse %d functions, %d edges", task_id,
             len(parsed["functions"]), len(parsed["call_edges"]))
    return parsed
