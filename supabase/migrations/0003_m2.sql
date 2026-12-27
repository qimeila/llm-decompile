-- 0003: M2 — trace 摘要 / 每函数 prompt / LLM 结果

create table if not exists public.traces (
  id          bigint generated always as identity primary key,
  task_id     text not null references public.tasks(id) on delete cascade,
  tx_hash     text not null,
  block_number bigint,
  selector    text,
  summary     jsonb,                        -- {storage: [...], calls: [...], from, to}
  created_at  timestamptz not null default now(),
  unique (task_id, tx_hash)
);
create index if not exists traces_task_idx on public.traces (task_id);

alter table public.function_results
  add column if not exists func_key text,
  add column if not exists prompt text;

create unique index if not exists function_results_task_func_key_idx
  on public.function_results (task_id, func_key);

alter table public.traces enable row level security;
