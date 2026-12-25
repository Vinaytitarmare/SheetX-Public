-- SheetX Manual JWT Auth Migration (bypasses Supabase Auth & 2-email/hr limit completely)
-- Safe to run on an existing SheetX database (whether or not auth_migration.sql was already run).
-- After running this, add SUPABASE_SERVICE_ROLE_KEY and JWT_SECRET to backend/.ENV.

-- 1. Create users table (stores email + scrypt password hash)
create table if not exists public.users (
  id uuid default gen_random_uuid() primary key,
  email text not null unique,
  password_hash text not null,
  created_at timestamp with time zone default now()
);

create index if not exists idx_users_email on public.users (lower(email));

-- 2. Create refresh_tokens table (stores ONLY SHA-256 hash of refresh tokens for rotation/revocation)
create table if not exists public.refresh_tokens (
  id uuid default gen_random_uuid() primary key,
  user_id uuid not null references public.users(id) on delete cascade,
  token_hash text not null unique,
  expires_at timestamp with time zone not null,
  revoked_at timestamp with time zone,
  created_at timestamp with time zone default now()
);

create index if not exists idx_refresh_tokens_user_id on public.refresh_tokens(user_id);
create index if not exists idx_refresh_tokens_hash on public.refresh_tokens(token_hash);

-- 3. Ensure sheets_metadata has owner_id & is_public pointing to public.users(id)
alter table public.sheets_metadata
  add column if not exists owner_id uuid,
  add column if not exists is_public boolean not null default false;

-- Drop any previous foreign key on sheets_metadata.owner_id (e.g., from auth.users)
do $$
declare
  fk_name text;
begin
  select tc.constraint_name into fk_name
  from information_schema.table_constraints tc
  join information_schema.key_column_usage kcu
    on tc.constraint_name = kcu.constraint_name
   and tc.table_schema = kcu.table_schema
  where tc.table_schema = 'public'
    and tc.table_name = 'sheets_metadata'
    and tc.constraint_type = 'FOREIGN KEY'
    and kcu.column_name = 'owner_id'
  limit 1;

  if fk_name is not null then
    execute format('alter table public.sheets_metadata drop constraint %I', fk_name);
  end if;
end $$;

-- Clear any stale auth.users IDs that don't exist in public.users before adding the new FK
update public.sheets_metadata
set owner_id = null, is_public = true
where owner_id is not null
  and not exists (select 1 from public.users u where u.id = sheets_metadata.owner_id);

alter table public.sheets_metadata
  add constraint fk_sheets_metadata_owner_id
  foreign key (owner_id) references public.users(id) on delete cascade;

-- Mark all pre-existing sheets as public demo files
update public.sheets_metadata
set is_public = true
where owner_id is null;

create index if not exists idx_sheets_metadata_owner_id on public.sheets_metadata(owner_id);
create index if not exists idx_sheets_metadata_is_public on public.sheets_metadata(is_public);

-- 4. Lock down ALL tables with RLS and NO anon/authenticated policies.
--    Because FastAPI is the single authority using SUPABASE_SERVICE_ROLE_KEY (server-side only),
--    nobody can bypass FastAPI using the public anon key.
alter table public.users enable row level security;
alter table public.refresh_tokens enable row level security;
alter table public.sheets_metadata enable row level security;
alter table public.sheet_rows enable row level security;

drop policy if exists "sheets_metadata_select" on public.sheets_metadata;
drop policy if exists "sheets_metadata_insert" on public.sheets_metadata;
drop policy if exists "sheets_metadata_update" on public.sheets_metadata;
drop policy if exists "sheets_metadata_delete" on public.sheets_metadata;

drop policy if exists "sheet_rows_select" on public.sheet_rows;
drop policy if exists "sheet_rows_insert" on public.sheet_rows;
drop policy if exists "sheet_rows_update" on public.sheet_rows;
drop policy if exists "sheet_rows_delete" on public.sheet_rows;

-- 5. Keep row-count trigger safe & lock RPCs exclusively to service_role
create or replace function public.update_row_count()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  if (TG_OP = 'INSERT') then
    update public.sheets_metadata set total_rows = total_rows + 1 where id = NEW.sheet_id;
  elsif (TG_OP = 'DELETE') then
    update public.sheets_metadata set total_rows = greatest(total_rows - 1, 0) where id = OLD.sheet_id;
  end if;
  return null;
end;
$$;

create or replace function public.shift_rows_down(p_sheet_id uuid, p_from_index int)
returns void
language plpgsql
security definer
set search_path = public
as $$
begin
  update public.sheet_rows
  set row_index = row_index + 1
  where sheet_id = p_sheet_id and row_index >= p_from_index;
end;
$$;

create or replace function public.shift_rows_up(p_sheet_id uuid, p_from_index int)
returns void
language plpgsql
security definer
set search_path = public
as $$
begin
  update public.sheet_rows
  set row_index = row_index - 1
  where sheet_id = p_sheet_id and row_index > p_from_index;
end;
$$;

revoke execute on function public.shift_rows_down(uuid, int) from public, anon, authenticated;
revoke execute on function public.shift_rows_up(uuid, int) from public, anon, authenticated;
grant execute on function public.shift_rows_down(uuid, int) to service_role;
grant execute on function public.shift_rows_up(uuid, int) to service_role;
