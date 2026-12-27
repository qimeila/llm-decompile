-- llm-decompile MVP schema (Supabase / Postgres 15+)
-- 运行：supabase db push 或在 Supabase SQL Editor 里执行

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- tasks：任务表，同时充当队列（FOR UPDATE SKIP LOCKED）
-- ---------------------------------------------------------------------------
create table if not exists public.tasks (
  id           text    primary key,              -- '<chain_id>:<小写地址>'，如 '1:0xc02a...'
  chain_id     integer not null,
  address      text    not null,                 -- 小写 0x... 地址
  code_hash    text,                             -- keccak256(runtime bytecode)
  status       text    not null default 'queued'
               check (status in ('queued','running','done','failed','cancelled')),
  stage        text,                             -- fetch_bytecode|trace|heimdall|gigahorse|llm|compile|aggregate|validate
  progress     integer not null default 0 check (progress between 0 and 100),
  attempts     integer not null default 0,
  options      jsonb   not null default '{}'::jsonb,
  error        jsonb,
  worker_id    text,
  locked_at    timestamptz,
  created_at   timestamptz not null default now(),
  started_at   timestamptz,
  finished_at  timestamptz,
  updated_at   timestamptz not null default now()
);

create index if not exists tasks_lookup_idx on public.tasks (chain_id, address, created_at desc);
create index if not exists tasks_queue_idx  on public.tasks (status, created_at) where status in ('queued','running');
-- 同一合约同一时间只允许一个活跃任务
create unique index if not exists tasks_one_active_per_contract
  on public.tasks (chain_id, address)
  where status in ('queued','running');

-- ---------------------------------------------------------------------------
-- task_events：阶段日志（排障 / 前端展示）
-- ---------------------------------------------------------------------------
create table if not exists public.task_events (
  id         bigint generated always as identity primary key,
  task_id    uuid not null references public.tasks(id) on delete cascade,
  stage      text,
  level      text not null default 'info',
  message    text,
  data       jsonb,
  created_at timestamptz not null default now()
);
create index if not exists task_events_task_idx on public.task_events (task_id, created_at);

-- ---------------------------------------------------------------------------
-- bytecodes：按 code_hash 缓存（同字节码可跨地址/跨链复用反编译结果）
-- ---------------------------------------------------------------------------
create table if not exists public.bytecodes (
  code_hash  text primary key,
  chain_id   integer not null,
  address    text not null,
  bytecode   text not null,
  size       integer not null,
  is_proxy   boolean not null default false,
  impl_address text,                              -- EIP-1967 / EIP-1167 实现地址
  created_at timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- results：任务终产物
-- ---------------------------------------------------------------------------
create table if not exists public.results (
  task_id      uuid primary key references public.tasks(id) on delete cascade,
  code_hash    text not null,
  contract_name text,
  source       text not null,
  abi          jsonb,
  confidence   numeric(4,3),
  compiled     boolean not null default false,
  validation   jsonb,
  artifacts    jsonb not null default '{}'::jsonb,   -- Storage 路径 / 统计
  created_at   timestamptz not null default now()
);
create index if not exists results_code_hash_idx on public.results (code_hash);

-- ---------------------------------------------------------------------------
-- function_results：函数级中间结果（调试 / 局部修复）
-- ---------------------------------------------------------------------------
create table if not exists public.function_results (
  id           uuid primary key default gen_random_uuid(),
  task_id      uuid not null references public.tasks(id) on delete cascade,
  selector     text,
  signature    text,
  source       text,
  compiled     boolean not null default false,
  repairs      integer not null default 0,
  model        text,
  prompt_tokens     integer,
  completion_tokens integer,
  error        text,
  created_at   timestamptz not null default now()
);
create index if not exists function_results_task_idx on public.function_results (task_id);

-- ---------------------------------------------------------------------------
-- validation_runs：历史交易差分回放记录
-- ---------------------------------------------------------------------------
create table if not exists public.validation_runs (
  id           uuid primary key default gen_random_uuid(),
  task_id      uuid not null references public.tasks(id) on delete cascade,
  tx_hash      text,
  block_number bigint,
  passed       boolean,
  diff         jsonb,
  created_at   timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- 触发器：updated_at
-- ---------------------------------------------------------------------------
create or replace function public.set_updated_at() returns trigger as $$
begin
  new.updated_at = now();
  return new;
end $$ language plpgsql;

drop trigger if exists tasks_set_updated_at on public.tasks;
create trigger tasks_set_updated_at
  before update on public.tasks
  for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- RLS：开启但暂不建 policy → anon/authenticated 无法直接读写；
-- service_role（SECRET_KEY）/ postgres 不受影响。API 层做鉴权。
-- ---------------------------------------------------------------------------
alter table public.tasks            enable row level security;
alter table public.task_events      enable row level security;
alter table public.bytecodes        enable row level security;
alter table public.results          enable row level security;
alter table public.function_results enable row level security;
alter table public.validation_runs  enable row level security;
