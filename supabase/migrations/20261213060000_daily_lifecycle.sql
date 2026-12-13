-- Apply to the consolidated site database after site-admin/schema.sql.
-- Only service_role may use these views and RPCs. No changes to display_items.
begin;
create schema lifecycle;
revoke all on schema lifecycle from public, anon, authenticated;
grant usage on schema lifecycle to service_role;
create table lifecycle.reviews (
 id uuid primary key, started timestamptz not null default clock_timestamp(),
 day date not null default (now() at time zone 'Asia/Shanghai')::date,
 state text not null default 'collecting' check (state in ('collecting','warming','blocked','ready')),
 report jsonb, snapshot jsonb
);
create table lifecycle.articles (
 pid text primary key, first_public date, last_click date, manual_keep boolean not null default false,
 offline_batch uuid, changed_at timestamptz
);
create table lifecycle.batches (
 id uuid primary key default gen_random_uuid(), created timestamptz not null default clock_timestamp(),
 actor uuid not null, review uuid references lifecycle.reviews, inventory text not null,
 operation text not null check (operation in ('offline','restore')),
 choice text not null, ids text[] not null check(cardinality(ids)>0),
 empty_days text[] not null, state text not null default 'approved'
 check (state in ('approved','deploying','applied','failed','cancelled')), finished timestamptz
);
create unique index one_release on lifecycle.batches ((true)) where state in ('approved','deploying');
grant select,insert,update on all tables in schema lifecycle to service_role;

-- Rank before filtering offline IDs. The hidden fourth HN story cannot backfill.
create view lifecycle.roster with (security_invoker=true) as
with base as (
 select d.processed_item_id::text pid,d.snapshot_date,d.rank,d.processed_title,
        lower(regexp_replace(coalesce(d.source_name,''),'[[:space:]_-]+','','g'))='hackernews' hn,
        lower(trim(coalesce(d.content_type,''))) not in ('paper','papers','hf_papers')
          and coalesce(d.source_name,'') !~* '\mpapers?\M' eligible
 from public.display_items d
)
select *, eligible and (not hn or count(*) filter(where hn and eligible) over
 (partition by snapshot_date order by rank, pid rows unbounded preceding)<=3) visible from base;

create view lifecycle.hidden with (security_invoker=true) as
select a.pid from lifecycle.articles a where a.offline_batch is not null
 and not exists(select 1 from lifecycle.batches b where b.state='deploying' and b.operation='restore' and a.pid=any(b.ids))
union select unnest(ids) from lifecycle.batches where state='deploying' and operation='offline';

create view public.published_display_items with (security_invoker=true) as
select d.* from public.display_items d where not exists
 (select 1 from lifecycle.hidden h where h.pid=d.processed_item_id::text);

create view public.published_edition_items with (security_invoker=true) as
select d.* from public.published_display_items d join lifecycle.roster r
 on r.pid=d.processed_item_id::text and r.snapshot_date=d.snapshot_date where r.visible;

create view public.daily_release_guard with (security_invoker=true) as
 select 'article' kind,pid value from lifecycle.hidden
 union all select 'daily',snapshot_date::text from lifecycle.roster r
 left join lifecycle.hidden h using(pid) group by snapshot_date
 having count(*) filter(where visible and h.pid is null)=0
 union all select 'deploying',id::text from lifecycle.batches where state='deploying'
 union all select 'schema','1';

grant select on lifecycle.roster,lifecycle.hidden to service_role;
revoke all on public.published_display_items,public.published_edition_items,public.daily_release_guard from public,anon,authenticated;
grant select on public.published_display_items,public.published_edition_items,public.daily_release_guard to service_role;

create function lifecycle.fingerprint() returns text language sql stable set search_path='' as $$
 select md5(string_agg(jsonb_build_array(r.pid,r.snapshot_date,r.rank,r.visible,r.processed_title,
   a.offline_batch,coalesce(a.manual_keep,false))::text,',' order by r.snapshot_date,r.pid))
 from lifecycle.roster r left join lifecycle.articles a using(pid)
$$;

create function public.daily_start_review(attempt uuid) returns void language plpgsql set search_path='' as $$
begin
 perform pg_advisory_xact_lock(612130601);
 if exists(select from lifecycle.batches where state='deploying') then raise exception 'release busy'; end if;
 insert into lifecycle.reviews(id) values(attempt);
 -- An unsuccessful refresh must not leave yesterday's approval executable.
 update lifecycle.batches set state='cancelled' where state='approved' and operation='offline';
end $$;

create function public.daily_failed_review(attempt uuid, reason text) returns void language sql set search_path='' as $$
 update lifecycle.reviews set state='blocked',report=jsonb_build_object('failure',left(reason,80))
 where id=attempt and state='collecting';
$$;

create function public.daily_review_context() returns jsonb language sql stable set search_path='' as $$
with past as (
 select distinct on (day) day,report,snapshot from lifecycle.reviews
 where state in ('warming','ready') and day < (now() at time zone 'Asia/Shanghai')::date
 order by day desc,started desc
), history as (
 select * from past where day >= (now() at time zone 'Asia/Shanghai')::date - 2
 union all (select day,report,snapshot from lifecycle.reviews where state='ready'
 and day < (now() at time zone 'Asia/Shanghai')::date-2 order by started desc limit 1)
), articles as (
 select r.pid id,(array_agg(r.processed_title order by r.snapshot_date desc))[1] title,
   coalesce(jsonb_agg(r.snapshot_date order by r.snapshot_date) filter(where visible),'[]') dates,
   a.first_public,a.last_click,coalesce(a.manual_keep,false) manual_keep
 from lifecycle.roster r left join lifecycle.articles a using(pid) where a.offline_batch is null
 group by r.pid,a.first_public,a.last_click,a.manual_keep
)
select jsonb_build_object('inventory',lifecycle.fingerprint(),
 'items',coalesce((select jsonb_agg(articles order by id) from articles),'[]'),
 'history',coalesce((select jsonb_agg(jsonb_build_object('run_day',day,'rule',report->'rule','snapshot',snapshot)) from history),'[]'),
 'applied',coalesce((select jsonb_agg(jsonb_build_object('day',(finished at time zone 'Asia/Shanghai')::date,
    'ids',ids,'empty',empty_days)) from lifecycle.batches where state='applied' and operation='offline'
    and finished>=now()-interval '91 days'),'[]'))
$$;

create function public.daily_record_review(report jsonb,snapshot jsonb) returns void
language plpgsql set search_path='' as $$
declare v_id uuid := (report->>'id')::uuid;
begin
 perform pg_advisory_xact_lock(612130601);
 if v_id is distinct from (select id from lifecycle.reviews order by started desc limit 1)
    or report->>'inventory' is distinct from lifecycle.fingerprint()
    or exists(select from lifecycle.batches where state='deploying')
    or (select count(*) from jsonb_object_keys(snapshot))<>90
    or report->>'state' not in ('ready','warming','blocked') then raise exception 'stale review'; end if;
 update lifecycle.reviews r set report=$1,snapshot=$2,state=$1->>'state'
 where id=v_id and state='collecting' and r.day=($1->>'run_day')::date;
 if not found then raise exception 'invalid review'; end if;
 if report->>'state' in ('ready','warming') then
   insert into lifecycle.articles(pid,first_public,last_click)
    select x->>'id',(x->>'first_public')::date,(x->>'last_click')::date from jsonb_array_elements(report->'items') x
    on conflict(pid) do update set first_public=least(lifecycle.articles.first_public,excluded.first_public),
      last_click=greatest(lifecycle.articles.last_click,excluded.last_click);
 end if;
 -- Keep the last trusted baseline even after a prolonged outage.
 update lifecycle.reviews set snapshot=null where day < current_date-30 and lifecycle.reviews.snapshot is not null
 and id is distinct from (select id from lifecycle.reviews where state='ready' order by started desc limit 1);
end $$;

create function public.daily_owner_action(p_actor uuid, op text, payload jsonb) returns jsonb
language plpgsql set search_path='' as $$
declare r lifecycle.reviews; b lifecycle.batches; plan jsonb; picked text[]; empty_days text[];
 choice text:=coalesce(payload->>'choice','standard'); result uuid;
begin
 if public.site_admin_authorize(p_actor) is not true then raise exception 'owner_required' using errcode='42501'; end if;
 if op<>'report' then perform pg_advisory_xact_lock(612130601); end if;
 select * into r from lifecycle.reviews order by started desc limit 1;
 if op='report' then
  return jsonb_build_object('state',r.state,'review',case when r.report ? 'items' then r.report end,'failure',r.report->>'failure',
    'history',coalesce((select jsonb_agg(to_jsonb(t)) from (select h.id,h.created,h.state,h.operation,h.choice,h.ids,h.empty_days,h.finished
      from lifecycle.batches h order by h.created desc limit 50) t),'[]'),
    'offline',coalesce((select jsonb_object_agg(pid,offline_batch) from lifecycle.articles where offline_batch is not null),'{}'));
 elsif op='approve' then
  if r.id is distinct from (payload->>'review')::uuid or r.state is distinct from 'ready'
    or r.day<>(now() at time zone 'Asia/Shanghai')::date or r.report->>'inventory' is distinct from lifecycle.fingerprint()
    or choice not in ('standard','inclusive') then raise exception 'stale or blocked review'; end if;
  plan:=r.report->'choices'->choice;
  if (plan->>'blocked')::boolean is not false then raise exception 'unsafe scope'; end if;
  picked:=array(select jsonb_array_elements_text(plan->'ids'));
  empty_days:=array(select jsonb_array_elements_text(plan->'empty'));
  if exists(select from unnest(picked) p left join lifecycle.articles a on a.pid=p
     where a.pid is null or a.offline_batch is not null or a.manual_keep or a.first_public is null
       or a.first_public>(r.report->>'end')::date-28 or a.last_click >=(r.report->>'start')::date)
    then raise exception 'protected article'; end if;
  insert into lifecycle.batches(actor,review,inventory,operation,choice,ids,empty_days)
    values(p_actor,r.id,lifecycle.fingerprint(),'offline',choice,picked,empty_days) returning id into result;
 elsif op='restore' then
  select array_agg(pid order by pid) into picked from lifecycle.articles
    where offline_batch=(payload->>'batch')::uuid and (payload->>'pid' is null or pid=payload->>'pid');
  if picked is null then raise exception 'nothing to restore'; end if;
  insert into lifecycle.batches(actor,inventory,operation,choice,ids,empty_days)
    values(p_actor,lifecycle.fingerprint(),'restore','manual',picked,'{}') returning id into result;
 elsif op='cancel' then
  update lifecycle.batches set state='cancelled' where id=(payload->>'batch')::uuid and state='approved' returning id into result;
  if not found then raise exception 'not pending'; end if;
 else raise exception 'invalid action'; end if;
 return jsonb_build_object('batch',result);
end $$;

-- Called only by the full release job under the shared production concurrency lock.
create function public.daily_release(batch uuid,op text) returns jsonb language plpgsql set search_path='' as $$
declare b lifecycle.batches; r lifecycle.reviews;
begin
 perform pg_advisory_xact_lock(612130601);
 select * into strict b from lifecycle.batches where id=batch for update;
 if op='status' then return jsonb_build_object('state',b.state); end if;
 if op='fail' and b.state='deploying' then
  update lifecycle.batches set state='failed',finished=now() where id=batch;
  return jsonb_build_object('state','failed');
 end if;
 if b.inventory is distinct from lifecycle.fingerprint() then raise exception 'inventory changed'; end if;
 if b.operation='offline' then
  select * into strict r from lifecycle.reviews order by started desc limit 1;
  if r.id<>b.review or r.state<>'ready' or r.day<>(now() at time zone 'Asia/Shanghai')::date
   or exists(select from lifecycle.articles where pid=any(b.ids) and
      (manual_keep or last_click>=(r.report->>'start')::date or offline_batch is not null))
   then raise exception 'stale approval'; end if;
 end if;
 if op='begin' and b.state='approved' then
  update lifecycle.batches set state='deploying' where id=batch;
  if not exists(select from public.published_edition_items) then raise exception 'empty release'; end if;
 elsif op='commit' and b.state='deploying' then
  update lifecycle.articles set offline_batch=case when b.operation='offline' then batch else null end,
    changed_at=now(),manual_keep=b.operation='restore' where pid=any(b.ids);
  update lifecycle.batches set state='applied',finished=now() where id=batch;
 elsif op<>'check' or b.state<>'deploying' then raise exception 'invalid release transition';
 end if;
 return jsonb_build_object('ids',b.ids,'empty',b.empty_days,'operation',b.operation);
end $$;

revoke execute on function lifecycle.fingerprint(),public.daily_start_review(uuid),public.daily_failed_review(uuid,text),public.daily_review_context(),
 public.daily_record_review(jsonb,jsonb),public.daily_owner_action(uuid,text,jsonb),public.daily_release(uuid,text)
 from public,anon,authenticated;
grant execute on function lifecycle.fingerprint(),public.daily_start_review(uuid),public.daily_failed_review(uuid,text),public.daily_review_context(),
 public.daily_record_review(jsonb,jsonb),public.daily_owner_action(uuid,text,jsonb),public.daily_release(uuid,text)
 to service_role;
notify pgrst,'reload schema';
commit;
