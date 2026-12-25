-- 1. Create the Metadata Table (Stores file info)
create table sheets_metadata (
  id uuid default gen_random_uuid() primary key,
  file_name text not null,
  created_at timestamp with time zone default now(),
  columns_schema jsonb not null, -- Stores headers like [{"key": "col_0", "name": "Date"}]
  total_rows int default 0,
  owner_id uuid references auth.users(id) on delete cascade,
  is_public boolean not null default false
);

-- 2. Create the Data Table (Stores actual rows)
create table sheet_rows (
  id uuid default gen_random_uuid() primary key,
  sheet_id uuid references sheets_metadata(id) on delete cascade, -- CASCADE deletes rows if metadata is deleted
  row_index int not null,
  row_data jsonb not null
);


create index idx_sheet_rows_sheet_id on sheet_rows(sheet_id);
create index idx_sheets_metadata_owner_id on sheets_metadata(owner_id);
create index idx_sheets_metadata_is_public on sheets_metadata(is_public);


create or replace function update_row_count()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  if (TG_OP = 'INSERT') then
    update sheets_metadata set total_rows = total_rows + 1 where id = NEW.sheet_id;
  elsif (TG_OP = 'DELETE') then
    update sheets_metadata set total_rows = greatest(total_rows - 1, 0) where id = OLD.sheet_id;
  end if;
  return null;
end;
$$;

-- 5. Attach Trigger to Table
create trigger trg_update_sheet_count
after insert or delete on sheet_rows
for each row
execute function update_row_count();

-- 6. RPC: Shift rows DOWN (increment row_index) for insert operations
create or replace function shift_rows_down(p_sheet_id uuid, p_from_index int)
returns void
language plpgsql
security invoker
set search_path = public
as $$
begin
  if not exists (
    select 1 from sheets_metadata m
    where m.id = p_sheet_id
      and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
  ) then
    raise exception 'Access denied';
  end if;

  update sheet_rows
  set row_index = row_index + 1
  where sheet_id = p_sheet_id and row_index >= p_from_index;
end;
$$;

-- 7. RPC: Shift rows UP (decrement row_index) for delete operations
create or replace function shift_rows_up(p_sheet_id uuid, p_from_index int)
returns void
language plpgsql
security invoker
set search_path = public
as $$
begin
  if not exists (
    select 1 from sheets_metadata m
    where m.id = p_sheet_id
      and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
  ) then
    raise exception 'Access denied';
  end if;

  update sheet_rows
  set row_index = row_index - 1
  where sheet_id = p_sheet_id and row_index > p_from_index;
end;
$$;

-- 8. Row Level Security (see auth_migration.sql for migrating existing DBs)
alter table sheets_metadata enable row level security;
alter table sheet_rows enable row level security;