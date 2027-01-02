-- 0008: deterministic mutability inference metadata.
-- Event topic resolution details live inside functions.event_logs JSONB
-- (topic0, signature_source, signature_status, signature_candidates).

alter table public.functions
  add column if not exists mutability_source text,
  add column if not exists mutability_confidence text,
  add column if not exists mutability_evidence jsonb not null default '[]'::jsonb;
