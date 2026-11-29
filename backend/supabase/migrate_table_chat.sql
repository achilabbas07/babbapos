-- =====================================================================
-- Chat Meja (QR) — bantuan cepat & chat singkat dua arah.
--
-- MENAMBAH DUA TABEL BARU (`chat_sessions`, `chat_messages`) yang hanya
-- MERUJUK identitas meja yang sudah ada (`tables.id`). TIDAK mengubah
-- skema, kolom, constraint, status, maupun aturan bisnis tabel `tables`.
--
-- Aman dijalankan berulang kali (idempoten).
--
-- ATURAN SESI: satu sesi berlaku tepat 5 menit sejak dibuka
-- (`expires_at = opened_at + 5 menit`) dan TIDAK diperpanjang tiap pesan.
-- Pesan dibatasi maksimum 160 karakter (divalidasi di backend).
-- =====================================================================

-- ---------- 1. Tabel sesi chat ----------
create table if not exists chat_sessions (
  id               text primary key,
  "tableId"        text not null references tables(id) on delete cascade,
  "tableName"      text not null default '',
  status           text not null default 'open' check (status in ('open','closed')),
  opened_at        timestamptz not null default now(),
  expires_at       timestamptz not null,
  closed_at        timestamptz,
  closed_by        text not null default '',
  last_message     text not null default '',
  last_message_at  timestamptz,
  last_sender      text not null default '',
  last_customer_at timestamptz,
  unread_count     integer not null default 0,
  message_count    integer not null default 0
);
create index if not exists chat_sessions_table_idx on chat_sessions("tableId");
create index if not exists chat_sessions_status_idx on chat_sessions(status, opened_at desc);

-- ---------- 2. Tabel pesan chat ----------
create table if not exists chat_messages (
  id          text primary key,
  "sessionId" text not null references chat_sessions(id) on delete cascade,
  "tableId"   text not null references tables(id) on delete cascade,
  sender      text not null check (sender in ('customer','staff')),
  "senderName" text not null default '',
  body        text not null,
  created_at  timestamptz not null default now()
);
create index if not exists chat_messages_session_idx on chat_messages("sessionId");

-- ---------- 3. Keamanan: anon key TIDAK boleh baca/tulis langsung ----------
alter table chat_sessions enable row level security;
alter table chat_messages enable row level security;

-- ---------- 4. Supabase Realtime untuk daftar sesi chat ----------
-- Daftar "Chat Meja" di sisi operasional perlu notifikasi seketika saat ada
-- chat pelanggan baru / belum ditangani.
do $$
begin
  if exists (select 1 from pg_publication where pubname = 'supabase_realtime')
     and not exists (
       select 1 from pg_publication_tables
       where pubname = 'supabase_realtime'
         and schemaname = 'public'
         and tablename = 'chat_sessions'
     ) then
    execute 'alter publication supabase_realtime add table public.chat_sessions';
    raise notice 'public.chat_sessions ditambahkan ke publication supabase_realtime';
  else
    raise notice 'public.chat_sessions sudah ada (atau publication supabase_realtime tidak ditemukan)';
  end if;
end $$;

alter table public.chat_sessions replica identity full;

grant select on table public.chat_sessions to anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on table public.chat_sessions from anon, authenticated;

do $$
begin
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public'
      and tablename = 'chat_sessions'
      and policyname = 'chat_sessions_readonly_realtime'
  ) then
    execute $p$
      create policy "chat_sessions_readonly_realtime"
        on public.chat_sessions
        for select
        to anon, authenticated
        using (true)
    $p$;
    raise notice 'policy chat_sessions_readonly_realtime dibuat';
  else
    raise notice 'policy chat_sessions_readonly_realtime sudah ada';
  end if;
end $$;

-- VERIFIKASI (jalankan manual setelah migration):
--   select tablename from pg_publication_tables
--    where pubname = 'supabase_realtime' and tablename = 'chat_sessions';
--   select policyname, cmd, roles from pg_policies
--    where schemaname = 'public' and tablename = 'chat_sessions';
