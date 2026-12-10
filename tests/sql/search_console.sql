-- Run in an empty disposable database with psql -v ON_ERROR_STOP=1.
create role anon;
create role authenticated;
create role service_role bypassrls;
create table display_items(snapshot_date date, processed_item_id text);
grant select on display_items to service_role;
\ir ../../supabase/migrations/20261210063627_search_console_page_performance.sql

insert into display_items
select (now() at time zone 'America/Los_Angeles')::date - 1, id
from unnest(array['winner','quiet','deep','new']) id;
set role service_role;
do $$
declare
  day date := (now() at time zone 'America/Los_Angeles')::date - 1;
  stamp timestamptz := now();
  pages jsonb := '[{"page_url":"https://www.amazingindex.com/article/winner","impressions":20,"clicks":2,"position":3},
                    {"page_url":"https://www.amazingindex.com/article/quiet","impressions":20,"clicks":0,"position":7},
                    {"page_url":"https://www.amazingindex.com/article/deep","impressions":20,"clicks":0,"position":35}]';
begin
  perform save_gsc_day(day, 'pending', stamp, '[]');
  assert (select state = 'pending' and clicks is null from gsc_yesterday_report);
  perform save_gsc_day(day, 'partial', stamp, pages);
  assert (select count(*) = 0 from gsc_page_performance);
  assert (select count(*) = 3 from gsc_yesterday_report where state = 'partial');
  for i in 0..6 loop
    perform save_gsc_day(day-i, 'final', stamp, pages);
  end loop;
  perform save_gsc_day(day, 'partial', stamp + interval '1 hour', pages);
  perform save_gsc_day(day, 'pending', stamp, '[]');
  assert (select state = 'final' from gsc_days where data_date = day);
  assert (select clicks = 14 and impressions = 140 and verdict = 'good' from gsc_page_performance where page_url like '%/winner');
  assert (select verdict = 'weak' from gsc_page_performance where page_url like '%/quiet');
  assert (select verdict = 'observe' from gsc_page_performance where page_url like '%/deep');
  assert (select count(*) = 2 from daily_card_signals);
  insert into daily_card_overrides values ('quiet', 'link', '/ai-topics/pricing'), ('new','inline',null);
  assert (select mode = 'link' and target_path = '/ai-topics/pricing' from daily_card_signals where processed_item_id = 'quiet');
  begin
    perform save_gsc_day(day, 'final', stamp + interval '1 hour', pages || (pages->0));
    raise exception 'Expected duplicate-page rollback';
  exception when unique_violation then null;
  end;
  assert (select fetched_at = stamp from gsc_days where data_date = day);
  assert (select count(*) = 3 from gsc_page_daily where data_date = day);
  assert not has_table_privilege('anon','gsc_page_daily','select');
  assert not has_table_privilege('authenticated','gsc_yesterday_report','select');
  assert not has_function_privilege('anon','save_gsc_day(date,text,timestamptz,jsonb)','execute');
end $$;
