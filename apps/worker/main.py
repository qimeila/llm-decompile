"""llm-decompile worker (M0): claim task -> fetch bytecode -> done."""
from __future__ import annotations

import logging
import signal
import time
from typing import Any, Dict

from apps.worker.stages.fetch_bytecode import NoCodeError, run_fetch_bytecode
from packages.core.config import Settings, load_settings
from packages.core.db import Database
from packages.core.rpc import AlchemyClient

log = logging.getLogger("llm-decompile.worker")

MAX_ATTEMPTS = 3
REAP_INTERVAL = 60.0
REAP_AFTER_MINUTES = 35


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

    def process(self, task: Dict[str, Any]) -> None:
        task_id = str(task["id"])
        log.info("task %s: start (chain=%s address=%s attempt=%s)",
                 task_id, task["chain_id"], task["address"], task.get("attempts"))
        try:
            run_fetch_bytecode(self.db, self.rpc, task)
            # ---- M0: pipeline ends after fetch_bytecode ----
            self.db.mark_done(task_id, stage="fetch_bytecode", progress=100)
            self.db.add_event(task_id, "fetch_bytecode", "info", "M0 pipeline complete")
            log.info("task %s: done", task_id)
        except NoCodeError as exc:
            log.warning("task %s: no code: %s", task_id, exc)
            self.db.mark_failed(task_id, {"code": "NO_CODE", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.exception("task %s: failed", task_id)
            error = {"code": type(exc).__name__, "message": str(exc)[:1000]}
            if int(task.get("attempts") or 0) < MAX_ATTEMPTS:
                self.db.requeue(task_id, error)
            else:
                self.db.mark_failed(task_id, error)


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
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
