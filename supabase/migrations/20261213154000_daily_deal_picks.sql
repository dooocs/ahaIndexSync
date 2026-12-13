-- Only the daily archive gets the optional supplement. Existing rows stay NULL.
begin;
set local lock_timeout = '5s';
alter table public.daily_archives add column if not exists deal_picks jsonb
  constraint daily_deal_picks_limit check (
    jsonb_typeof(deal_picks) = 'array' and jsonb_array_length(deal_picks) <= 3
  );

-- 02:00 normally consumes the preceding day's 07:17 collection. A later
-- same-day run may use a fresher completed batch. Never use future snapshots.
create or replace function public.sync_daily_deal_candidates(p_date date)
returns table (sub_source_type text, title text, url text, content text, deal jsonb)
language sql stable security invoker set search_path = '' as $$
  with batch as (
    select r.id, r.snapshot_date, r.started_at, r.finished_at
    from public.octp_scrape_runs r
    where r.snapshot_date between p_date - 1 and p_date
      and r.summary->>'collection_schedule' = 'deals'
      and r.summary->>'write_supabase' = 'true'
      and r.status in ('success', 'partial') and r.finished_at is not null
    order by r.snapshot_date desc, r.finished_at desc, r.id desc
    limit 1
  )
  select o.sub_source_type::text, o.title::text, o.url::text, left(o.content, 500),
         o.context_content->'deal'
  from batch b
  join public.octp_raw_item_observations o on o.snapshot_date = b.snapshot_date
    and o.updated_date between b.started_at and b.finished_at
  join public.octp_scraper_configs c on c.sub_source_type = o.sub_source_type
  where c.enabled and c.archived_at is null and left(o.sub_source_type, 6) = 'deals_'
    and o.extra->>'source_tag' = '优惠信息'
    and jsonb_typeof(o.context_content->'deal') = 'object'
    and exists (
      select 1 from public.octp_scrape_tasks t
      where t.run_id = b.id and t.sub_source_type = o.sub_source_type
        and t.status = 'success' and t.items_written > 0
    )
  order by o.sub_source_type, o.id
$$;
revoke all on function public.sync_daily_deal_candidates(date) from public, anon, authenticated;
grant execute on function public.sync_daily_deal_candidates(date) to service_role;
notify pgrst, 'reload schema';
commit;
