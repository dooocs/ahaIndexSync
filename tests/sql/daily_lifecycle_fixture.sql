-- Empty, disposable PostgreSQL database only. Run the migration next,
-- SET ROLE service_role, then tests/sql/daily_lifecycle.sql.
create role service_role bypassrls;
create role anon;
create role authenticated;
create table public.site_owner(user_id uuid default gen_random_uuid());
insert into public.site_owner default values;
create function public.site_admin_authorize(p_actor uuid) returns boolean language sql as $$
 select exists(select from public.site_owner where user_id=p_actor)
$$;
create table display_items(processed_item_id text, snapshot_date date, rank int,
 processed_title text, source_name text, content_type text);
insert into display_items values ('a','2026-01-01',1,'abc','GitHub','news');
insert into display_items select chr(96+i),'2026-01-02',i,'Item','Hacker News','news' from generate_series(1,4) i;
grant select on public.site_owner, public.display_items to service_role;
