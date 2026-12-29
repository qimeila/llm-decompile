-- 0004: proxy resolution metadata
-- Supports EIP-1967, EIP-1967 beacon, EIP-1167 (including vanity optimisation),
-- and EIP-2535 Diamond facets.

alter table public.bytecodes
  add column if not exists beacon_address text,
  add column if not exists proxy_type text,
  add column if not exists proxy_targets jsonb not null default '[]'::jsonb;

alter table public.tasks
  add column if not exists is_proxy boolean not null default false,
  add column if not exists proxy_type text,
  add column if not exists implementation_address text,
  add column if not exists beacon_address text,
  add column if not exists proxy_targets jsonb not null default '[]'::jsonb,
  add column if not exists analysis_code_hash text;
