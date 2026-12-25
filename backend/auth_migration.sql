  -- SheetX Supabase Auth + Row Level Security (RLS) Migration
  -- Safe to run on an existing SheetX database via Supabase SQL Editor.

  -- 1. Add ownership and public demo flags to sheets_metadata
  alter table public.sheets_metadata
    add column if not exists owner_id uuid references auth.users(id) on delete cascade,
    add column if not exists is_public boolean not null default false;

  -- Keep all pre-existing sheets open as public demo files
  update public.sheets_metadata
  set is_public = true
  where owner_id is null;

  create index if not exists idx_sheets_metadata_owner_id on public.sheets_metadata(owner_id);
  create index if not exists idx_sheets_metadata_is_public on public.sheets_metadata(is_public);

  -- 2. Prevent spoofed owner_id / private-sheet creation by anonymous users via RLS
  alter table public.sheets_metadata enable row level security;
  alter table public.sheet_rows enable row level security;

  -- Drop old policies if re-running this migration
  drop policy if exists "sheets_metadata_select" on public.sheets_metadata;
  drop policy if exists "sheets_metadata_insert" on public.sheets_metadata;
  drop policy if exists "sheets_metadata_update" on public.sheets_metadata;
  drop policy if exists "sheets_metadata_delete" on public.sheets_metadata;

  drop policy if exists "sheet_rows_select" on public.sheet_rows;
  drop policy if exists "sheet_rows_insert" on public.sheet_rows;
  drop policy if exists "sheet_rows_update" on public.sheet_rows;
  drop policy if exists "sheet_rows_delete" on public.sheet_rows;

  -- sheets_metadata policies:
  --   * SELECT: public demo sheets OR caller's own private sheets
  create policy "sheets_metadata_select"
    on public.sheets_metadata
    for select
    using (is_public = true or (auth.uid() is not null and owner_id = auth.uid()));

  --   * INSERT:
  --       - anonymous users can only create public demo sheets (owner_id must be null)
  --       - signed-in users can only create sheets owned by themselves
  create policy "sheets_metadata_insert"
    on public.sheets_metadata
    for insert
    with check (
      (auth.uid() is null and is_public = true and owner_id is null)
      or (auth.uid() is not null and owner_id = auth.uid() and is_public = false)
    );

  --   * UPDATE: public demo sheets (editable by all) OR caller's own sheets
  --     WITH CHECK prevents flipping a public sheet private or changing owner_id
  create policy "sheets_metadata_update"
    on public.sheets_metadata
    for update
    using (is_public = true or (auth.uid() is not null and owner_id = auth.uid()))
    with check (
      (is_public = true and owner_id is null)
      or (auth.uid() is not null and owner_id = auth.uid())
    );

  --   * DELETE: ONLY the sheet's actual owner. Public demo sheets (owner_id is null) CANNOT be deleted!
  create policy "sheets_metadata_delete"
    on public.sheets_metadata
    for delete
    using (auth.uid() is not null and owner_id = auth.uid());

  -- sheet_rows policies: inherit visibility/permissions from parent sheets_metadata
  create policy "sheet_rows_select"
    on public.sheet_rows
    for select
    using (
      exists (
        select 1 from public.sheets_metadata m
        where m.id = sheet_rows.sheet_id
          and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
      )
    );

  create policy "sheet_rows_insert"
    on public.sheet_rows
    for insert
    with check (
      exists (
        select 1 from public.sheets_metadata m
        where m.id = sheet_rows.sheet_id
          and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
      )
    );

  create policy "sheet_rows_update"
    on public.sheet_rows
    for update
    using (
      exists (
        select 1 from public.sheets_metadata m
        where m.id = sheet_rows.sheet_id
          and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
      )
    )
    with check (
      exists (
        select 1 from public.sheets_metadata m
        where m.id = sheet_rows.sheet_id
          and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
      )
    );

  create policy "sheet_rows_delete"
    on public.sheet_rows
    for delete
    using (
      exists (
        select 1 from public.sheets_metadata m
        where m.id = sheet_rows.sheet_id
          and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
      )
    );

  -- 3. Secure RPC functions against direct cross-tenant abuse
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
  security invoker
  set search_path = public
  as $$
  begin
    if not exists (
      select 1 from public.sheets_metadata m
      where m.id = p_sheet_id
        and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
    ) then
      raise exception 'Access denied';
    end if;

    update public.sheet_rows
    set row_index = row_index + 1
    where sheet_id = p_sheet_id and row_index >= p_from_index;
  end;
  $$;

  create or replace function public.shift_rows_up(p_sheet_id uuid, p_from_index int)
  returns void
  language plpgsql
  security invoker
  set search_path = public
  as $$
  begin
    if not exists (
      select 1 from public.sheets_metadata m
      where m.id = p_sheet_id
        and (m.is_public = true or (auth.uid() is not null and m.owner_id = auth.uid()))
    ) then
      raise exception 'Access denied';
    end if;

    update public.sheet_rows
    set row_index = row_index - 1
    where sheet_id = p_sheet_id and row_index > p_from_index;
  end;
  $$;
