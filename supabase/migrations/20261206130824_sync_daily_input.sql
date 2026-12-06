-- Daily subscriptions and projections are owned by the Sync consumer.
begin;

create table if not exists public.sync_daily_sources (
  sub_source_type text primary key references public.octp_scraper_configs(sub_source_type) on update cascade,
  source_name text not null check (btrim(source_name) <> ''),
  source_type text not null check (btrim(source_type) <> ''),
  content_type text not null check (btrim(content_type) <> ''),
  source_tag text not null default '',
  priority integer not null default 100,
  enabled boolean not null default false
);
alter table public.sync_daily_sources enable row level security;
revoke all on public.sync_daily_sources from public, anon, authenticated;
grant select, insert, update on public.sync_daily_sources to authenticated;
grant select, insert, update on public.sync_daily_sources to service_role;

-- Apply the same operator identity used by the consolidated ranking settings.
do $$
declare admin_expression text;
begin
  select qual into strict admin_expression from pg_policies
    where schemaname='public' and tablename='rank_group_configs' and policyname='consolidated_admin_access';
  if admin_expression is null then raise exception 'Missing ranking administrator policy'; end if;
  if not exists (select from pg_policies where schemaname='public' and tablename='sync_daily_sources'
    and policyname='manage_daily_subscriptions') then
    execute format('create policy manage_daily_subscriptions on public.sync_daily_sources for all to authenticated using (%s) with check (%s)',admin_expression,admin_expression);
  end if;
end $$;

with handoff as (
  select input->'sources' as sources from public.octp_pipelines where slug='aha_daily_handoff'
), mappings as (
  select c.*, s.name as legacy_name,s.source_type as legacy_type,s.content_type as legacy_content,
    s.enabled as legacy_enabled,s.config->>'source_tag' as legacy_tag,s.priority as legacy_priority,
    h.sources->c.sub_source_type as old_subscription
  from public.octp_scraper_configs c cross join handoff h
  left join public.scraper_configs s on s.scraper_type<>'octopus' and
    (s.id=c.id or c.sub_source_type=trim(both '_' from regexp_replace(lower(s.slug),'[^a-z0-9]+','_','g')))
  where c.archived_at is null
)
insert into public.sync_daily_sources (sub_source_type,source_name,source_type,content_type,source_tag,priority,enabled)
select sub_source_type,
  coalesce(case when legacy_enabled then legacy_name end,old_subscription->>'source_name',legacy_name,name),
  coalesce(case when legacy_enabled then legacy_type end,old_subscription->>'source_type',legacy_type,source_type),
  coalesce(case when legacy_enabled then legacy_content end,old_subscription->>'content_type',legacy_content,item_type),
  coalesce(case when legacy_enabled then legacy_tag end,old_subscription->>'source_tag',legacy_tag,sub_source_type),
  coalesce(legacy_priority,priority),coalesce(legacy_enabled,false) or old_subscription is not null
from mappings on conflict (sub_source_type) do nothing;

create or replace function public.sync_prepare_daily_input(p_date date,p_test boolean,p_preview boolean default false)
returns jsonb language plpgsql security invoker set search_path = '' as $$
declare
  batch_run public.octp_scrape_runs%rowtype;
  history boolean := false;
  missing text[];
  failed text[];
  batch jsonb;
  ids jsonb;
  receipt jsonb;
  raw_table text := case when p_test then 'raw_items_test' else 'raw_items' end;
  body_table text := case when p_test then 'items_content_test' else 'items_content' end;
  written integer;
begin
  if p_date is null or p_test is null or p_preview is null then raise exception 'Date, target and preview are required'; end if;
  select * into batch_run from public.octp_scrape_runs where snapshot_date=p_date
    and summary->>'collection_schedule'='daily' and summary->>'write_supabase'='true'
    order by started_at desc,id desc limit 1;
  if batch_run.id is null then
    -- The imported legacy data predates the first collector batch receipt.
    select p_date < (now() at time zone 'Asia/Shanghai')::date and exists (
      select from public.octp_raw_item_observations where snapshot_date=p_date and extra ? 'legacy_sync_id'
    ) into history;
    if not history then return jsonb_build_object('state','waiting'); end if;
  elsif batch_run.status='running' then
    return jsonb_build_object('state','waiting','run_id',batch_run.id);
  elsif batch_run.status not in ('success','partial') or batch_run.finished_at is null
       or coalesce((batch_run.summary->>'written')::int,0) <= 0 then
    return jsonb_build_object('state','failed','run_id',batch_run.id,'reason','collection has no committed output');
  else
    select array_agg(s.sub_source_type order by s.sub_source_type) into missing
    from public.sync_daily_sources s join public.octp_scraper_configs c using(sub_source_type)
    where c.archived_at is null and c.enabled and c.collection_schedule='daily' and s.enabled
      and not (coalesce(batch_run.summary->'channels','[]'::jsonb) ? s.sub_source_type);
    if missing is not null then
      return jsonb_build_object('state','failed','reason','collection omitted scheduled channels','channels',missing);
    end if;
    select array_agg(distinct sub_source_type order by sub_source_type) into failed
      from public.octp_scrape_tasks where run_id=batch_run.id and status in ('failed','partial');
  end if;
  if not p_preview then perform pg_advisory_xact_lock(hashtext('sync_prepare_daily_input'),hashtext(raw_table)); end if;

  with chosen as (
    select distinct on (o.id) o.*,s.source_name as daily_name,s.content_type as daily_content,
      s.source_type as daily_type,s.source_tag
    from public.octp_raw_item_observations o join public.sync_daily_sources s using(sub_source_type)
    join public.octp_scraper_configs c using(sub_source_type)
    where o.snapshot_date=p_date and s.enabled and c.archived_at is null
    order by o.id,s.priority,s.sub_source_type
  ), shaped as (
    select o.id,o.title,o.url as original_url,o.daily_name as source_name,o.daily_content as content_type,
      o.daily_type as source_type,coalesce(o.author_id,'') as author,coalesce(o.author_url,'') as author_url,
      coalesce(o.metrics,'{}') as raw_metrics,o.source_published_date as published_at,
      coalesce(o.scrape_config_snapshot,'{}') as scraper_config_snapshot,
      coalesce(o.extra,'{}') || jsonb_strip_nulls(jsonb_build_object(
        'source_tag',coalesce(nullif(o.extra->>'source_tag',''),nullif(o.source_tag,''),o.sub_source_type),
        'octopus',jsonb_build_object('raw_item_id',o.id,'sub_source_type',o.sub_source_type,'item_type',o.item_type),
        'top_comments',o.context_content->'top_comments','related_repositories',o.context_content->'related_repositories',
        'web_search',o.context_content->'web_search','readme_excerpt',left(o.context_content->>'readme',800))) as extra,
      left(coalesce(nullif(concat_ws(E'\n\n',
        coalesce(nullif(btrim(o.context_content->>'original_content'),''),nullif(btrim(o.content),''),nullif(btrim(o.context_content->>'readme'),'')),
        case when comments.body is not null then E'Top comments:\n'||comments.body end),''),o.title),12000) as raw_body
    from chosen o left join lateral (
      select string_agg('- '||coalesce(nullif(comment->>'author','')||': ','')||left(btrim(comment->>'text'),600),E'\n' order by pos) as body
      from jsonb_array_elements(case when jsonb_typeof(o.context_content->'top_comments')='array'
        then o.context_content->'top_comments' else '[]'::jsonb end) with ordinality as t(comment,pos)
      where pos<=10 and nullif(btrim(comment->>'text'),'') is not null
    ) comments on true
  )
  select jsonb_agg(to_jsonb(shaped) order by id),jsonb_agg(id order by id) into batch,ids from shaped;
  if ids is null then return jsonb_build_object('state','failed','reason','no subscribed observations'); end if;
  receipt:=jsonb_build_object('state','ready','run_id',batch_run.id,'collection_status',coalesce(batch_run.status,'historical'),
    'failed_channels',coalesce(to_jsonb(failed),'[]'::jsonb),'count',jsonb_array_length(ids),'item_ids',ids);
  if p_preview then return receipt; end if;

  execute format($q$
    insert into public.%I as r
      (id,title,original_url,source_name,source_type,content_type,author,author_url,raw_metrics,extra,
       published_at,snapshot_date,scraper_slug,scraper_config_snapshot)
    select x.id,x.title,x.original_url,x.source_name,x.source_type,x.content_type,x.author,x.author_url,
      x.raw_metrics,x.extra,x.published_at,$2,'octopus',x.scraper_config_snapshot
    from jsonb_to_recordset($1) as x(id text,title text,original_url text,source_name text,source_type text,
      content_type text,author text,author_url text,raw_metrics jsonb,extra jsonb,published_at timestamptz,scraper_config_snapshot jsonb)
    on conflict (id) do update set title=excluded.title, original_url=excluded.original_url,source_name=excluded.source_name,
      source_type=excluded.source_type,content_type=excluded.content_type,author=excluded.author,author_url=excluded.author_url,
      raw_metrics=excluded.raw_metrics,extra=excluded.extra,published_at=excluded.published_at,snapshot_date=excluded.snapshot_date,
      scraper_slug=excluded.scraper_slug,scraper_config_snapshot=excluded.scraper_config_snapshot
    where r.snapshot_date is null or r.snapshot_date<=excluded.snapshot_date
  $q$,raw_table) using batch,p_date;
  get diagnostics written = row_count;
  if written<>jsonb_array_length(ids) then raise exception 'Newer projected inputs exist in % for a requested item on %',raw_table,p_date; end if;
  execute format($q$
    insert into public.%I as b (item_id,raw_body) select x.id,x.raw_body
    from jsonb_to_recordset($1) as x(id text,raw_body text)
    on conflict (item_id) do update set raw_body=excluded.raw_body,enriched_body=null,
      enriched_at=null,enriched_source=null,enriched_quality=null
    where b.raw_body is distinct from excluded.raw_body
  $q$,body_table) using batch;
  return receipt;
end $$;
revoke all on function public.sync_prepare_daily_input(date,boolean,boolean) from public,anon,authenticated;
grant execute on function public.sync_prepare_daily_input(date,boolean,boolean) to service_role;
notify pgrst, 'reload schema';
commit;
