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

    def cancel_task(self, task_id: str, reason: Optional[str] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'cancelled', locked_at = null,
                        error = %s::jsonb, updated_at = now()
                    where id = %s
                    """,
                    (_json({"code": "CANCELLED", "message": reason or "task cancelled"}),
                     task_id),
                )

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
                        stage = coalesce(t.checkpoint_stage, 'fetch_bytecode'),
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

    def set_checkpoint(self, task_id: str, stage: str, progress: int = 0) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set checkpoint_stage = %s, stage = %s, progress = %s, updated_at = now()
                    where id = %s
                    """,
                    (stage, stage, max(0, min(100, int(progress))), task_id),
                )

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

    def set_proxy_info(self, task_id: str, is_proxy: bool, proxy_type: Optional[str] = None,
                       implementation_address: Optional[str] = None,
                       beacon_address: Optional[str] = None,
                       proxy_targets: Optional[List[Dict[str, Any]]] = None,
                       analysis_code_hash: Optional[str] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set is_proxy = %s,
                        proxy_type = %s,
                        implementation_address = %s,
                        beacon_address = %s,
                        proxy_targets = %s::jsonb,
                        analysis_code_hash = %s,
                        updated_at = now()
                    where id = %s
                    """,
                    (bool(is_proxy), proxy_type, implementation_address, beacon_address,
                     json.dumps(proxy_targets or [], ensure_ascii=False),
                     analysis_code_hash, task_id),
                )

    def mark_done(self, task_id: str, stage: Optional[str] = None, progress: int = 100) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.tasks
                    set status = 'done', progress = %s, stage = coalesce(%s, stage),
                        finished_at = now(), locked_at = null, error = null, updated_at = now()
                    where id = %s and status = 'running'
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
                    where id = %s and status = 'running'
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
                      size: int, is_proxy: bool = False, impl_address: Optional[str] = None,
                      beacon_address: Optional[str] = None,
                      proxy_type: Optional[str] = None,
                      proxy_targets: Optional[List[Dict[str, Any]]] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.bytecodes
                        (code_hash, chain_id, address, bytecode, size, is_proxy, impl_address,
                         beacon_address, proxy_type, proxy_targets)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    on conflict (code_hash) do nothing
                    """,
                    (code_hash, chain_id, address, bytecode, size, is_proxy, impl_address,
                     beacon_address, proxy_type,
                     json.dumps(proxy_targets or [], ensure_ascii=False)),
                )

    def get_bytecode(self, code_hash: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select * from public.bytecodes where code_hash = %s", (code_hash,))
                return cur.fetchone()

    # ------------------------------------------------------------- M1 analysis
    def replace_signatures(self, task_id: str, source: str, rows: List[Dict[str, Any]],
                           replace: bool = True) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                if replace:
                    cur.execute("delete from public.signatures where task_id = %s and source = %s",
                                (task_id, source))
                for row in rows:
                    if not row.get("selector"):
                        continue
                    cur.execute(
                        """
                        insert into public.signatures
                            (task_id, selector, signature, args, outputs, source,
                             state_mutability)
                        values (%s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
                        on conflict (task_id, selector, source) do update
                        set signature = excluded.signature,
                            args = excluded.args,
                            outputs = excluded.outputs,
                            state_mutability = excluded.state_mutability
                        """,
                        (task_id, row["selector"], row.get("signature"),
                         json.dumps(row.get("args") or []),
                         json.dumps(row.get("outputs") or []), source,
                         row.get("state_mutability")),
                    )

    def replace_functions(self, task_id: str, rows: List[Dict[str, Any]],
                          replace: bool = True) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                if replace:
                    cur.execute("delete from public.functions where task_id = %s", (task_id,))
                for row in rows:
                    cur.execute(
                        """
                        insert into public.functions
                            (task_id, func_key, name, selector, is_public, is_inner,
                             tac, tac_text, event_logs)
                        values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb)
                        on conflict (task_id, func_key) do update
                        set name = excluded.name, selector = excluded.selector,
                            is_public = excluded.is_public, is_inner = excluded.is_inner,
                            tac = excluded.tac, tac_text = excluded.tac_text,
                            event_logs = excluded.event_logs
                        """,
                        (task_id, row["func_key"], row.get("name"), row.get("selector"),
                         bool(row.get("is_public")), bool(row.get("is_inner")),
                         json.dumps(row.get("statements") or []), row.get("tac_text"),
                         json.dumps(row.get("event_logs") or [], ensure_ascii=False)),
                    )

    def update_function_resolution(self, task_id: str, func_key: str,
                                   name: Optional[str], name_status: Optional[str],
                                   name_source: Optional[str], name_candidates: Any,
                                   param_types: Any,
                                   state_mutability: Optional[str],
                                   output_types: Any = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.functions
                    set name = %s,
                        name_status = %s,
                        name_source = %s,
                        name_candidates = %s::jsonb,
                        param_types = %s::jsonb,
                        state_mutability = %s,
                        output_types = coalesce(%s::jsonb, output_types)
                    where task_id = %s and func_key = %s
                    """,
                    (name, name_status, name_source,
                     json.dumps(name_candidates or [], ensure_ascii=False),
                     json.dumps(param_types or [], ensure_ascii=False),
                     state_mutability,
                     None if output_types is None else json.dumps(output_types, ensure_ascii=False),
                     task_id, func_key),
                )

    def update_function_mutability(self, task_id: str, func_key: str,
                                   state_mutability: Optional[str],
                                   source: Optional[str],
                                   confidence: Optional[str],
                                   evidence: Any = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.functions
                    set state_mutability = %s,
                        mutability_source = %s,
                        mutability_confidence = %s,
                        mutability_evidence = %s::jsonb
                    where task_id = %s and func_key = %s
                    """,
                    (state_mutability, source, confidence,
                     json.dumps(evidence or [], ensure_ascii=False),
                     task_id, func_key),
                )

    def update_function_event_logs(self, task_id: str, func_key: str,
                                   event_logs: Any) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.functions
                    set event_logs = %s::jsonb
                    where task_id = %s and func_key = %s
                    """,
                    (json.dumps(event_logs or [], ensure_ascii=False), task_id, func_key),
                )

    def update_function_header(self, task_id: str, func_key: str,
                               header: Optional[str]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update public.functions set frozen_header = %s "
                    "where task_id = %s and func_key = %s",
                    (header, task_id, func_key),
                )

    def replace_call_edges(self, task_id: str, rows: List[Dict[str, Any]],
                           replace: bool = True) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                if replace:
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

    # --------------------------------------------------------------- M2 traces
    def replace_traces(self, task_id: str, rows: List[Dict[str, Any]]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.traces where task_id = %s", (task_id,))
                for row in rows:
                    cur.execute(
                        """
                        insert into public.traces (task_id, tx_hash, block_number, selector, summary)
                        values (%s, %s, %s, %s, %s::jsonb)
                        on conflict (task_id, tx_hash) do update
                        set block_number = excluded.block_number,
                            selector = excluded.selector,
                            summary = excluded.summary
                        """,
                        (task_id, row["tx_hash"], row.get("block_number"), row.get("selector"),
                         json.dumps(row.get("summary") or {}, ensure_ascii=False)),
                    )

    def get_traces(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from public.traces where task_id = %s order by block_number desc",
                    (task_id,),
                )
                return cur.fetchall()

    # -------------------------------------------------- M2 function_results
    def clear_function_results(self, task_id: str) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.function_results where task_id = %s", (task_id,))

    def save_function_prompt(self, task_id: str, func_key: str, selector: Optional[str],
                             signature: Optional[str], prompt: str) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.function_results (task_id, func_key, selector, signature, prompt)
                    values (%s, %s, %s, %s, %s)
                    on conflict (task_id, func_key) do update
                    set selector = excluded.selector,
                        signature = excluded.signature,
                        prompt = excluded.prompt
                    """,
                    (task_id, func_key, selector, signature, prompt),
                )

    def save_function_source(self, task_id: str, func_key: str, source: Optional[str],
                             compiled: Optional[bool] = None, repairs: Optional[int] = None,
                             model: Optional[str] = None, prompt_tokens: Optional[int] = None,
                             completion_tokens: Optional[int] = None,
                             error: Optional[str] = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.function_results
                    set source = coalesce(%s, source),
                        compiled = coalesce(%s, compiled),
                        repairs = coalesce(%s, repairs),
                        model = coalesce(%s, model),
                        prompt_tokens = coalesce(%s, prompt_tokens),
                        completion_tokens = coalesce(%s, completion_tokens),
                        error = %s
                    where task_id = %s and func_key = %s
                    """,
                    (source, compiled, repairs, model, prompt_tokens, completion_tokens,
                     error, task_id, func_key),
                )

    def get_function_results(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from public.function_results where task_id = %s order by func_key",
                    (task_id,),
                )
                return cur.fetchall()

    # --------------------------------------------------------------- M2 results
    def save_result(self, task_id: str, code_hash: str, contract_name: Optional[str],
                    source: str, abi: Any = None, confidence: Optional[float] = None,
                    compiled: bool = False, validation: Any = None, artifacts: Any = None) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.results
                        (task_id, code_hash, contract_name, source, abi, confidence, compiled,
                         validation, artifacts)
                    values (%s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb)
                    on conflict (task_id) do update
                    set code_hash = excluded.code_hash,
                        contract_name = excluded.contract_name,
                        source = excluded.source,
                        abi = excluded.abi,
                        confidence = excluded.confidence,
                        compiled = excluded.compiled,
                        validation = excluded.validation,
                        artifacts = excluded.artifacts
                    """,
                    (task_id, code_hash, contract_name, source,
                     None if abi is None else json.dumps(abi, ensure_ascii=False),
                     confidence, bool(compiled),
                     None if validation is None else json.dumps(validation, ensure_ascii=False),
                     json.dumps(artifacts or {}, ensure_ascii=False)),
                )

    # ------------------------------------------------------------ M3 validation
    def clear_validation_runs(self, task_id: str) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.validation_runs where task_id = %s", (task_id,))

    def add_validation_run(self, task_id: str, tx_hash: str, block_number: Optional[int],
                           passed: bool, diff: Any) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into public.validation_runs (task_id, tx_hash, block_number, passed, diff)
                    values (%s, %s, %s, %s, %s::jsonb)
                    """,
                    (task_id, tx_hash, block_number, bool(passed),
                     json.dumps(diff, ensure_ascii=False)),
                )

    def get_validation_runs(self, task_id: str) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from public.validation_runs where task_id = %s order by id",
                    (task_id,),
                )
                return cur.fetchall()

    def update_result_validation(self, task_id: str, validation: Any,
                                 confidence: Optional[float]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.results
                    set validation = %s::jsonb, confidence = %s
                    where task_id = %s
                    """,
                    (json.dumps(validation, ensure_ascii=False) if validation is not None else None,
                     confidence, task_id),
                )
