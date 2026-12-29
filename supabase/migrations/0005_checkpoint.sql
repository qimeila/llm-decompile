-- 0005: stage checkpoint for resuming failed pipelines without redoing work.

alter table public.tasks
  add column if not exists checkpoint_stage text;

create index if not exists tasks_checkpoint_stage_idx
  on public.tasks (id, checkpoint_stage);
