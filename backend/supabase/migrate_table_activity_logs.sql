-- Audit trail for successful move-table and merge-bill operations.
create table if not exists public.table_activity_logs (
  id              text primary key,
  type            text not null check (type in ('MOVE_TABLE', 'MERGE_BILL')),
  "timestamp"     timestamptz not null default now(),
  "userId"        text,
  "userName"      text not null default '',
  "billId"        text not null,
  "sourceBillId"  text,
  "fromTableId"   text,
  "toTableId"     text
);

create index if not exists table_activity_logs_timestamp_idx
  on public.table_activity_logs ("timestamp" desc);
create index if not exists table_activity_logs_from_table_idx
  on public.table_activity_logs ("fromTableId", "timestamp" desc);
create index if not exists table_activity_logs_to_table_idx
  on public.table_activity_logs ("toTableId", "timestamp" desc);

alter table public.table_activity_logs enable row level security;
