-- personal-agent v2 - Supabase schema
--
-- Supabase dashboard -> SQL Editor -> ye poora file paste karke Run karo.
-- Dobara chalane pe bhi kuch nahi todega (idempotent).
--
-- Paanch tables:
--   conversations    - per chat history + pending confirmation + last update id
--   memory_entries   - agent ki yaad (append + keyword search)
--   bot_state        - chhoti key-value (Telegram getUpdates offset)
--   inbox            - sirf optional dispatcher ke liye (fast path)
--   tasks            - lambe kaam, jo kai runs me chalte hain
--
-- Row Level Security: teeno tables pe ON. Sirf ek policy hai - anon role
-- `inbox` me INSERT kar sakta hai (dispatcher ka kaam). Iske alawa anon ko
-- kuch nahi dikhta aur kuch nahi chhed sakta. Service key RLS bypass karti hai
-- aur wo sirf GitHub Actions ke andar hoti hai.

-- --------------------------------------------------------------- conversations
create table if not exists public.conversations (
  chat_id        bigint primary key,
  messages       jsonb       not null default '[]'::jsonb,
  pending        jsonb,
  last_update_id bigint      not null default 0,
  updated_at     timestamptz not null default now()
);

-- -------------------------------------------------------------------- memory
create table if not exists public.memory_entries (
  id         bigserial primary key,
  chat_id    bigint,
  text       text        not null,
  tags       text[]      not null default '{}',
  created_at timestamptz not null default now()
);

create index if not exists memory_entries_created_idx
  on public.memory_entries (created_at desc);

-- --------------------------------------------------------------------- tasks
-- Ek task kai Actions runs me chal sakta hai: har run ek step uthata hai.
create table if not exists public.tasks (
  id         bigserial primary key,
  chat_id    bigint      not null,
  goal       text        not null,
  steps      jsonb       not null default '[]'::jsonb,   -- ["step 1", "step 2"]
  results    jsonb       not null default '[]'::jsonb,   -- [{"step": 1, "text": "..."}]
  cursor     int         not null default 0,
  status     text        not null default 'pending',      -- pending | done | failed
  note       text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists tasks_runnable_idx on public.tasks (status, id);

-- ------------------------------------------------------------------ bot state
create table if not exists public.bot_state (
  key        text primary key,
  value      jsonb,
  updated_at timestamptz not null default now()
);

-- --------------------------------------------------------------------- inbox
create table if not exists public.inbox (
  id            bigserial primary key,
  update_id     bigint      not null unique,
  chat_id       bigint      not null,
  kind          text        not null default 'message',  -- message | callback
  text          text,
  callback_data text,
  processed     boolean     not null default false,
  created_at    timestamptz not null default now()
);

create index if not exists inbox_pending_idx on public.inbox (processed, id);

-- Photo / voice note ke liye. Purane install pe bhi chal jaayega.
alter table public.inbox add column if not exists file_id     text;
alter table public.inbox add column if not exists caption     text;
alter table public.inbox add column if not exists mime_type   text;

-- ----------------------------------------------------------------------- RLS
alter table public.conversations  enable row level security;
alter table public.memory_entries enable row level security;
alter table public.bot_state      enable row level security;
alter table public.tasks          enable row level security;
alter table public.inbox          enable row level security;

-- Dispatcher (anon key) sirf insert kar sakta hai. Purani policy hata ke nayi
-- lagate hain taaki dobara chalane pe duplicate na bane.
drop policy if exists inbox_anon_insert on public.inbox;
create policy inbox_anon_insert
  on public.inbox
  for insert
  to anon
  with check (true);

-- conversations, memory_entries aur bot_state pe koi policy nahi hai - matlab
-- anon aur authenticated roles ko kuch nahi dikhega, kuch nahi likh sakenge.
-- service_role RLS bypass karti hai, isliye worker sab kuch kar leta hai.

-- ------------------------------------------------------------------- cleanup
-- Purani processed inbox rows (agar kabhi bachi hain) hata do.
delete from public.inbox where processed = true and created_at < now() - interval '1 day';
