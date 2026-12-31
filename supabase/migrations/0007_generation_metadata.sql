-- 0007: deterministic generation metadata
-- - event logs extracted from Gigahorse TAC
-- - ABI outputs and frozen function headers
-- - selector-coverage validation metadata

alter table public.functions
  add column if not exists output_types jsonb not null default '[]'::jsonb,
  add column if not exists frozen_header text,
  add column if not exists event_logs jsonb not null default '[]'::jsonb;

alter table public.signatures
  add column if not exists outputs jsonb not null default '[]'::jsonb;
