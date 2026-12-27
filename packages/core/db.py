"""Supabase Postgres access layer (psycopg3)."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

ACTIVE_STATUSES = ("queued", "running")


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False)


class Database:
    def __init__(self, conninfo: str, max_size: int = 5):
        self._pool = ConnectionPool(
            conninfo,
            min_size=1,
            max_size=max_size,
            kwargs={"row_factory": dict_row, "connect_timeout": 15},
        )
        if getattr(self._pool, "closed", False):
            self._pool.open()

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as conn:
            yield conn

    # ------------------------------------------------------------------ health
    def health(self) -> bool:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select 1 as ok")
                row = cur.fetchone()
                return bool(row and row.get("ok") == 1)

    # ------------------------------------------------------------------- tasks
    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.tasks where id = %s", (task_id,))
                return cur.fetchone()

    def find_active_task(self, chain_id: int, address: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select * from public.tasks
                    where chain_id = %s and address = %s and status in ('queued', 'running')
                    order by created_at desc
                    limit 1
                    """,
                    (chain_id, address),
                )
                return cur.fetchone()

    def find_latest_done_task(self, chain_id: int, address: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select * from public.tasks
                    where chain_id = %s and address = %s and status = 'done'
                    order by finished_at desc nulls last, created_at desc
                    limit 1
                    """,
                    (chain_id, address),
                )
                return cur.fetchone()

    def latest_task_for_contract(self, chain_id: int, address: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select * from public.tasks
                    where chain_id = %s and address = %s
                    order by created_at desc
                    limit 1
                    """,
                    (chain_id, address),
                )
                return cur.fetchone()

    @staticmethod
    def task_id(chain_id: int, address: str) -> str:
        return "%d:%s" % (chain_id, address)

    def get_or_create_task(self, chain_id: int, address: str) -> Tuple[Dict[str, Any], bool]:
        """task id 确定性生成（chain_id:address）。返回 (task, created)。"""
        task_id = self.task_id(chain_id, address)
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.tasks (id, chain_id, address)
                    values (%s, %s, %s)
                    on conflict (id) do nothing
                    returning *
                    """,
                    (task_id, chain_id, address),
                )
                row = cur.fetchone()
                if row is not None:
                    return row, True
                cur.execute("select * from public.tasks where id = %s", (task_id,))
                return cur.fetchone(), False

    def claim_task(self, worker_id: str) -> Optional[Dict[str, Any]]:
        """FOR UPDATE SKIP LOCKED 认领一个 queued 任务。"""
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    with next as (
                        select id from public.tasks
                        where status = 'queued'
                        order by created_at
                        for update skip locked
                        limit 1
                    )
                    update public.tasks t
                    set status = 'running',
                        stage = 'fetch_bytecode',
                        progress = 0,
                        started_at = coalesce(t.started_at, now()),
                        locked_at = now(),
                        worker_id = %s,
                        attempts = t.attempts + 1,
                        updated_at = now()
                    where t.id = (select id from next)
                    returning t.*
                    """,
                    (worker_id,),
                )
                return cur.fetchone()

    def update_stage(self, task_id: str, stage: str, progress: int) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update public.tasks set stage = %s, progress = %s, updated_at = now() where id = %s",
                    (stage, max(0, min(100, int(progress))), task_id),
                )

    def set_code_hash(self, task_id: str, code_hash: str) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update public.tasks set code_hash = %s, updated_at = now() where id = %s",
                    (code_hash, task_id),
                )

    def mark_done(self, task_id: str, stage: Optional[str] = None, progress: int = 100) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'done', progress = %s, stage = coalesce(%s, stage),
                        finished_at = now(), locked_at = null, error = null, updated_at = now()
                    where id = %s
                    """,
                    (progress, stage, task_id),
                )

    def mark_failed(self, task_id: str, error: Dict[str, Any]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'failed', error = %s::jsonb, finished_at = now(),
                        locked_at = null, updated_at = now()
                    where id = %s
                    """,
                    (_json(error), task_id),
                )

    def requeue(self, task_id: str, error: Optional[Dict[str, Any]] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'queued', stage = null, progress = 0, error = %s::jsonb,
                        locked_at = null, worker_id = null, updated_at = now()
                    where id = %s
                    """,
                    (_json(error), task_id),
                )

    def reap_stuck(self, minutes: int = 35) -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'queued', stage = null, progress = 0, locked_at = null,
                        worker_id = null, updated_at = now()
                    where status = 'running' and locked_at < now() - make_interval(mins => %s)
                    """,
                    (minutes,),
                )
                return cur.rowcount or 0

    # ------------------------------------------------------------------- events
    def add_event(self, task_id: str, stage: Optional[str], level: str = "info",
                  message: Optional[str] = None, data: Any = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.task_events (task_id, stage, level, message, data)
                    values (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (task_id, stage, level, message, _json(data)),
                )

    # ------------------------------------------------------------------ results
    def get_result(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.results where task_id = %s", (task_id,))
                return cur.fetchone()

    # ---------------------------------------------------------------- bytecodes
    def save_bytecode(self, code_hash: str, chain_id: int, address: str, bytecode: str,
                      size: int, is_proxy: bool = False, impl_address: Optional[str] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.bytecodes (code_hash, chain_id, address, bytecode, size, is_proxy, impl_address)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    on conflict (code_hash) do nothing
                    """,
                    (code_hash, chain_id, address, bytecode, size, is_proxy, impl_address),
                )

    def get_bytecode(self, code_hash: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.bytecodes where code_hash = %s", (code_hash,))
                return cur.fetchone()

    # ------------------------------------------------------------- M1 analysis
    def replace_signatures(self, task_id: str, source: str, rows: List[Dict[str, Any]]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.signatures where task_id = %s and source = %s",
                            (task_id, source))
                for row in rows:
                    if not row.get("selector"):
                        continue
                    cur.execute(
                        """
                        insert into public.signatures (task_id, selector, signature, args, source)
                        values (%s, %s, %s, %s::jsonb, %s)
                        on conflict (task_id, selector, source) do update
                        set signature = excluded.signature, args = excluded.args
                        """,
                        (task_id, row["selector"], row.get("signature"),
                         json.dumps(row.get("args") or []), source),
                    )

    def replace_functions(self, task_id: str, rows: List[Dict[str, Any]]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.functions where task_id = %s", (task_id,))
                for row in rows:
                    cur.execute(
                        """
                        insert into public.functions
                            (task_id, func_key, name, selector, is_public, is_inner, tac, tac_text)
                        values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                        """,
                        (task_id, row["func_key"], row.get("name"), row.get("selector"),
                         bool(row.get("is_public")), bool(row.get("is_inner")),
                         json.dumps(row.get("statements") or []), row.get("tac_text")),
                    )

    def replace_call_edges(self, task_id: str, rows: List[Dict[str, Any]]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.call_edges where task_id = %s", (task_id,))
                for row in rows:
                    cur.execute(
                        """
                        insert into public.call_edges (task_id, caller, callee, block)
                        values (%s, %s, %s, %s)
                        on conflict (task_id, caller, callee, block) do nothing
                        """,
                        (task_id, row["caller"], row["callee"], row.get("block")),
                    )

    def get_functions(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.functions where task_id = %s order by func_key", (task_id,))
                return cur.fetchall()

    def get_signatures(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.signatures where task_id = %s order by selector", (task_id,))
                return cur.fetchall()

    def get_call_edges(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.call_edges where task_id = %s", (task_id,))
                return cur.fetchall()
