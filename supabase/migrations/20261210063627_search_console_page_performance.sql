-- One Google Web Search property per installation. Raw metrics are for the build
-- and reporting jobs only. A missing URL is never materialized as a zero.
create table public.gsc_days (
  data_date date primary key,
  state text not null check (state in ('pending', 'partial', 'final')),
  fetched_at timestamptz not null
);
create table public.gsc_page_daily (
  data_date date not null references public.gsc_days,
  page_url text not null,
  impressions bigint not null check (impressions > 0),
  clicks bigint not null check (clicks >= 0),
  position double precision not null check (position >= 1),
  primary key (data_date, page_url)
);

-- An editor can point a story at an existing on-site topic or keep it inline.
-- These overrides live outside display_items so re-ranking cannot erase them.
create table public.daily_card_overrides (
  processed_item_id text primary key,
  mode text not null check (mode in ('link','inline')),
  target_path text check (target_path ~ '^/([A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+$'),
  check (mode = 'link' or target_path is null)
);
alter table public.gsc_days enable row level security;
alter table public.gsc_page_daily enable row level security;
alter table public.daily_card_overrides enable row level security;

-- One transaction per day. Out-of-order retries cannot demote a finalized day,
-- replace a newer snapshot with an older one, or leave half a page list.
create function public.save_gsc_day(p_date date, p_state text, p_fetched_at timestamptz, p_pages jsonb)
returns void language plpgsql security invoker set search_path = '' as $$
begin
  if p_state = 'pending' and p_pages = '[]'::jsonb then
    insert into public.gsc_days values (p_date, p_state, p_fetched_at)
      on conflict (data_date) do nothing;
    return;
  end if;
  if p_state = 'pending' or jsonb_typeof(p_pages) is distinct from 'array' or jsonb_array_length(p_pages) = 0 then
    raise exception 'Expected nonempty page results';
  end if;
  insert into public.gsc_days as d (data_date, state, fetched_at)
    values (p_date, p_state, p_fetched_at)
    on conflict (data_date) do update set state = excluded.state, fetched_at = excluded.fetched_at
    where (d.state <> 'final' or excluded.state = 'final')
      and (excluded.fetched_at >= d.fetched_at or (d.state = 'partial' and excluded.state = 'final'));
  if not found then return; end if;
  delete from public.gsc_page_daily where data_date = p_date;
  insert into public.gsc_page_daily (data_date, page_url, impressions, clicks, position)
    select p_date, r.page_url, r.impressions, r.clicks, r.position
    from jsonb_to_recordset(p_pages) as r(page_url text, impressions bigint, clicks bigint, position double precision);
end;
$$;

create view public.gsc_page_performance with (security_invoker = true) as
with stats as (
  select p.page_url, sum(p.clicks)::bigint as clicks, sum(p.impressions)::bigint as impressions,
         count(*) as observed_days, count(*) filter (where p.clicks > 0) as clicked_days,
         sum(p.position * p.impressions) / sum(p.impressions) as position
    from public.gsc_page_daily p join public.gsc_days d using (data_date)
   where d.state = 'final'
     and p.data_date >= (now() at time zone 'America/Los_Angeles')::date - 28
     and p.data_date < (now() at time zone 'America/Los_Angeles')::date
   group by p.page_url
)
select stats.*, clicks::numeric / impressions as ctr,
       case when clicks >= 3 and clicked_days >= 2 then 'good'
            when clicks = 0 and impressions >= 100 and observed_days >= 7 and position <= 10 then 'weak'
            else 'observe' end as verdict
from stats;

-- Day-one feedback and its freshness are visible even when Google is late.
-- The sustained 28-day grade is separate; only that grade changes card links.
create view public.gsc_yesterday_report with (security_invoker = true) as
select t.data_date, coalesce(d.state, 'pending') as state, p.page_url,
       p.impressions, p.clicks, p.position,
       case when p.clicks >= 3 then 'good'
            when p.clicks = 0 and p.impressions >= 100 and p.position <= 10 then 'weak'
            else 'observe' end as daily_signal,
       coalesce(g.verdict, 'observe') as verdict_28d
  from (select (now() at time zone 'America/Los_Angeles')::date - 1 as data_date) t
  left join public.gsc_days d using (data_date)
  left join public.gsc_page_daily p using (data_date)
  left join public.gsc_page_performance g using (page_url);

create view public.daily_card_signals with (security_invoker = true) as
select i.snapshot_date, i.processed_item_id,
       coalesce(o.mode, case when p.verdict = 'good' then 'link' else 'inline' end) as mode,
       o.target_path
  from public.display_items i
  left join public.gsc_page_performance p
    on p.page_url = 'https://www.amazingindex.com/article/' || i.processed_item_id
  left join public.daily_card_overrides o on o.processed_item_id = i.processed_item_id
 where o.mode is not null or p.verdict in ('good', 'weak');

revoke all on public.gsc_days, public.gsc_page_daily, public.daily_card_overrides,
  public.gsc_page_performance, public.gsc_yesterday_report, public.daily_card_signals from public, anon, authenticated;
grant select, insert, update, delete on public.gsc_days, public.gsc_page_daily,
  public.daily_card_overrides to service_role;
grant select on public.gsc_page_performance, public.gsc_yesterday_report, public.daily_card_signals to service_role;
revoke all on function public.save_gsc_day(date, text, timestamptz, jsonb) from public, anon, authenticated;
grant execute on function public.save_gsc_day(date, text, timestamptz, jsonb) to service_role;
