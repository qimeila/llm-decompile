"""llm-decompile worker: claim task -> fetch_bytecode -> heimdall -> gigahorse -> done."""
from __future__ import annotations

import logging
import signal
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

from apps.worker.stages.aggregate import run_aggregate
from apps.worker.stages.assemble import run_assemble
from apps.worker.stages.fetch_bytecode import NoCodeError, run_fetch_bytecode
from apps.worker.stages.gigahorse import run_gigahorse
from apps.worker.stages.heimdall import run_heimdall
from apps.worker.stages.llm import run_llm
from apps.worker.stages.resolve import run_resolve
from apps.worker.stages.trace import run_trace
from apps.worker.stages.validate import run_validate
from packages.core.config import Settings, load_settings
from packages.core.db import Database
from packages.core.rpc import AlchemyClient

log = logging.getLogger("llm-decompile.worker")

MAX_ATTEMPTS = 3
REAP_INTERVAL = 60.0
REAP_AFTER_MINUTES = 35


def task_workdir(task: Dict[str, Any]) -> Path:
    return Path(tempfile.gettempdir()) / "llm-decompile" / ("%s_%s" % (task["chain_id"], task["address"]))


def _hex_body(value: str) -> str:
    v = (value or "").strip().lower()
    if v.startswith("0x"):
        v = v[2:]
    return v


class Worker:
    def __init__(self, settings: Settings, db: Database, rpc: AlchemyClient):
        self.settings = settings
        self.db = db
        self.rpc = rpc
        self._stop = False

    def stop(self, *_: Any) -> None:
        self._stop = True

    def run_forever(self) -> None:
        last_reap = 0.0
        while not self._stop:
            try:
                if time.time() - last_reap >= REAP_INTERVAL:
                    n = self.db.reap_stuck(REAP_AFTER_MINUTES)
                    if n:
                        log.warning("requeued %d stuck task(s)", n)
                    last_reap = time.time()

                task = self.db.claim_task(self.settings.worker_id)
                if task is None:
                    time.sleep(self.settings.poll_interval)
                    continue
                self.process(task)
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("worker loop error")
                time.sleep(self.settings.poll_interval)

    def _task_cancelled(self, task_id: str) -> bool:
        current = self.db.get_task(task_id) or {}
        return current.get("status") == "cancelled"

    def process(self, task: Dict[str, Any]) -> None:
        task_id = str(task["id"])
        log.info("task %s: start (chain=%s address=%s attempt=%s)",
                 task_id, task["chain_id"], task["address"], task.get("attempts"))
        try:
            if self._task_cancelled(task_id):
                log.info("task %s: cancelled before start", task_id)
                return

            # ---- M0: fetch bytecode + proxy resolution ----
            checkpoint = str(task.get("checkpoint_stage") or "fetch_bytecode")
            fetch_result = None
            if checkpoint in ("fetch_bytecode", "trace", "heimdall", "gigahorse",
                              "resolve", "assemble", "llm", "aggregate", "validate"):
                fetch_result = run_fetch_bytecode(self.db, self.rpc, task)
                task.update({
                    "code_hash": fetch_result.code_hash,
                    "is_proxy": fetch_result.is_proxy,
                    "proxy_type": fetch_result.proxy_type,
                    "implementation_address": fetch_result.implementation_address,
                    "beacon_address": fetch_result.beacon_address,
                    "proxy_targets": fetch_result.proxy_targets,
                    "analysis_code_hash": fetch_result.analysis_code_hash,
                    "proxy": fetch_result.proxy,
                })

            if self._task_cancelled(task_id):
                log.info("task %s: cancelled after fetch", task_id)
                return

            stage_order = ("fetch_bytecode", "trace", "heimdall", "gigahorse",
                           "resolve", "assemble", "llm", "aggregate", "validate")
            checkpoint_index = stage_order.index(checkpoint) if checkpoint in stage_order else 0

            # ---- M2: Tenderly trace 关键具体值 ----
            if checkpoint_index <= 1:
                run_trace(self.db, self.settings, task)

            if self._task_cancelled(task_id):
                log.info("task %s: cancelled after trace", task_id)
                return

            # ---- M1: static analysis ----
            if checkpoint_index <= 3:
                # A normal contract has one self target. A proxy has its resolved
                # implementation (or all Diamond facets) as analysis targets.
                if fetch_result is None:
                    raise RuntimeError("checkpoint resume missing fetch result")
                targets = fetch_result.analysis_targets
                base_workdir = task_workdir(task)
                for index, target in enumerate(targets):
                    if self._task_cancelled(task_id):
                        log.info("task %s: cancelled during static analysis", task_id)
                        return
                    target_workdir = (base_workdir / ("target_%d" % index)
                                      if len(targets) > 1 else base_workdir)
                    bytecode_hex = _hex_body(target.bytecode)
                    key_prefix = "" if len(targets) == 1 else ("%s:" % target.address[2:10])
                    replace = index == 0
                    run_heimdall(self.db, task, target_workdir, bytecode_hex, replace=replace)
                    run_gigahorse(self.db, task, target_workdir, bytecode_hex,
                                  replace=replace, key_prefix=key_prefix)

            if self._task_cancelled(task_id):
                log.info("task %s: cancelled before llm", task_id)
                return

            # ---- selector -> ABI signature resolution ----
            if checkpoint_index <= 4:
                run_resolve(self.db, task)

            # ---- M2: prompt -> LLM -> aggregate/compile ----
            if checkpoint_index <= 5:
                run_assemble(self.db, task)
            if checkpoint_index <= 6:
                run_llm(self.db, self.settings, task)
            if self._task_cancelled(task_id):
                log.info("task %s: cancelled after llm", task_id)
                return
            aggregate_result = None
            if checkpoint_index <= 7:
                aggregate_result = run_aggregate(self.db, self.settings, task)
                # On compile failure, keep the checkpoint at aggregate so a
                # later attempt retries aggregate with existing LLM sources.
                if aggregate_result.get("compiled"):
                    self.db.set_checkpoint(task_id, "validate", 90)

            if self._task_cancelled(task_id):
                log.info("task %s: cancelled after aggregate", task_id)
                return

            if aggregate_result is not None and not aggregate_result.get("compiled"):
                log.warning("task %s: aggregate compiled=False", task_id)
                if self._task_cancelled(task_id):
                    return
                if int(task.get("attempts") or 0) < MAX_ATTEMPTS:
                    self.db.requeue(task_id, {
                        "code": "COMPILE_FAILED",
                        "message": "decompiled source does not compile",
                    })
                else:
                    self.db.mark_failed(task_id, {
                        "code": "COMPILE_FAILED",
                        "message": "decompiled source does not compile",
                    })
                return

            # ---- M3: 语义验证（debug_traceCall + stateOverride） ----
            if checkpoint_index <= 8:
                run_validate(self.db, self.settings, task)

            self.db.mark_done(task_id, stage="validate", progress=100)
            self.db.add_event(task_id, "validate", "info", "M3 pipeline complete")
            log.info("task %s: done", task_id)
        except NoCodeError as exc:
            log.warning("task %s: no code: %s", task_id, exc)
            self.db.mark_failed(task_id, {"code": "NO_CODE", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("task %s: failed", task_id)
            error = {"code": type(exc).__name__, "message": str(exc)[:1000]}
            if self._task_cancelled(task_id):
                log.info("task %s: cancelled; suppressing failure requeue", task_id)
                return
            if int(task.get("attempts") or 0) < MAX_ATTEMPTS:
                self.db.requeue(task_id, error)
            else:
                self.db.mark_failed(task_id, error)


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx 会把带 API key 的 URL 打进日志，降噪
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    settings = load_settings()
    db = Database(settings.database_url)
    rpc = AlchemyClient(settings)
    worker = Worker(settings, db, rpc)

    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)

    log.info("worker %s started (poll=%.1fs)", settings.worker_id, settings.poll_interval)
    try:
        worker.run_forever()
    finally:
        db.close()
        log.info("worker stopped")


if __name__ == "__main__":
    main()
