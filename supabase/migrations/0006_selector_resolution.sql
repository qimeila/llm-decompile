-- 0006: selector -> ABI signature resolution metadata (no target-source lookup)

alter table public.functions
  add column if not exists name_status text,
  add column if not exists name_source text,
  add column if not exists name_candidates jsonb not null default '[]'::jsonb,
  add column if not exists param_types jsonb not null default '[]'::jsonb,
  add column if not exists state_mutability text;

alter table public.signatures
  add column if not exists state_mutability text;
