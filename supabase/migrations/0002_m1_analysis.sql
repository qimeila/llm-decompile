-- 0002: M1 静态分析产物（Gigahorse TAC / 函数签名 / 调用边）

create table if not exists public.functions (
  id          bigint generated always as identity primary key,
  task_id     text not null references public.tasks(id) on delete cascade,
  func_key    text not null,               -- gigahorse 函数入口偏移，如 '0x57'
  name        text,                        -- HighLevelFunctionName，如 'set(uint256)'
  selector    text,                        -- 公开函数 selector，如 '0x60fe47b1'
  is_public   boolean not null default false,
  is_inner    boolean not null default false,
  tac         jsonb,                       -- 结构化 TAC 语句列表
  tac_text    text,                        -- 可读 TAC（M2 prompt 直接用）
  created_at  timestamptz not null default now(),
  unique (task_id, func_key)
);
create index if not exists functions_task_idx on public.functions (task_id);

create table if not exists public.signatures (
  id          bigint generated always as identity primary key,
  task_id     text not null references public.tasks(id) on delete cascade,
  selector    text not null,               -- '0x60fe47b1'
  signature   text,                        -- 'set(uint256)'；Heimdall 原型时为 null
  args        jsonb not null default '[]'::jsonb,
  source      text not null,               -- 'heimdall' | 'gigahorse'
  created_at  timestamptz not null default now(),
  unique (task_id, selector, source)
);
create index if not exists signatures_task_idx on public.signatures (task_id);

create table if not exists public.call_edges (
  id          bigint generated always as identity primary key,
  task_id     text not null references public.tasks(id) on delete cascade,
  caller      text not null,               -- 调用者 func_key
  callee      text not null,               -- 被调用者 func_key
  block       text,                        -- 调用发生的 block 偏移
  created_at  timestamptz not null default now(),
  unique (task_id, caller, callee, block)
);
create index if not exists call_edges_task_idx on public.call_edges (task_id);

-- RLS：开但无 policy → anon 不可访问；service_role / postgres 照常
alter table public.functions  enable row level security;
alter table public.signatures enable row level security;
alter table public.call_edges enable row level security;
