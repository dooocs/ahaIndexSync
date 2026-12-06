-- Run in an empty disposable PostgreSQL database with psql -v ON_ERROR_STOP=1.
create role anon;
create role authenticated;
create role service_role bypassrls;
create table rank_group_configs(id int);
alter table rank_group_configs enable row level security;
create policy consolidated_admin_access on rank_group_configs to authenticated
  using (current_setting('app.admin',true)='yes') with check (current_setting('app.admin',true)='yes');
create table scraper_configs(id uuid,slug text,name text,scraper_type text,source_type text,content_type text,config jsonb,enabled bool,priority int);
create table octp_scraper_configs(id uuid,sub_source_type text unique,name text,source_type text,item_type text,enabled bool,priority int,collection_schedule text,archived_at timestamptz);
create table octp_pipelines(slug text,input jsonb);
create table octp_scrape_runs(id uuid default gen_random_uuid(),snapshot_date date,summary jsonb,started_at timestamptz default now(),finished_at timestamptz,status text);
create table octp_scrape_tasks(run_id uuid,sub_source_type text,status text);
create table octp_raw_item_observations(id text,url text,snapshot_date date,sub_source_type text,title text,author_id text,author_url text,
  item_type text,metrics jsonb,source_published_date timestamptz,scrape_config_snapshot jsonb,extra jsonb,content text,context_content jsonb);
create table raw_items(id text primary key,title text,original_url text,source_name text,source_type text,content_type text,author text,
  author_url text,raw_metrics jsonb,extra jsonb,published_at timestamptz,snapshot_date date,scraper_slug text,scraper_config_snapshot jsonb);
create table raw_items_test(like raw_items including all);
create table items_content(item_id text primary key references raw_items(id),raw_body text,enriched_body text,enriched_at timestamptz,enriched_source text,enriched_quality float);
create table items_content_test(like items_content including all);
insert into scraper_configs(slug,name,scraper_type,source_type,content_type,enabled,priority) values ('news','News','rss','NEWS','article',true,1);
insert into octp_scraper_configs(sub_source_type,name,source_type,item_type,enabled,priority,collection_schedule)
  values ('news','News','NEWS','news',true,1,'daily'),('show','Show','NEWS','show',true,9,'daily'),('independent','Feed','NEWS','feed',true,5,null);
insert into octp_pipelines values ('aha_daily_handoff','{"sources":{"show":{"source_name":"Show HN","content_type":"article"}}}');
\ir ../../supabase/migrations/20261206130824_sync_daily_input.sql

do $$
declare
  day date:='2026-06-02';
  plan jsonb:='{"collection_schedule":"daily","channels":["news","show"],"write_supabase":true,"written":3}';
  rid uuid;
  r jsonb;
begin
  assert (select count(*) from sync_daily_sources where enabled)=2;
  assert not has_function_privilege('authenticated','sync_prepare_daily_input(date,boolean,boolean)','EXECUTE');
  insert into octp_raw_item_observations(id,url,snapshot_date,sub_source_type,title,item_type,content,context_content) values
    ('a','https://fixture.test/a',day,'news','First','news','blurb','{"original_content":"Full body","top_comments":[{"author":"A","text":"Comment"}]}'),
    ('a','https://fixture.test/a',day,'show','Same link','show','second',null),
    ('b','https://fixture.test/b',day,'show','Another','show',null,null),
    ('c','https://fixture.test/c',day,'independent','Unsubscribed','news','body',null);
  insert into octp_scrape_runs(snapshot_date,summary,status,finished_at) values (day,'{"write_supabase":true}','success',now());
  assert sync_prepare_daily_input(day,true,true)->>'state'='waiting';
  insert into octp_scrape_runs(snapshot_date,summary,status) values(day,plan,'running') returning id into rid;
  assert sync_prepare_daily_input(day,true,true)->>'state'='waiting';
  update octp_scrape_runs set status='failed',finished_at=now() where id=rid;
  assert sync_prepare_daily_input(day,true,false)->>'state'='failed';
  update octp_scrape_runs set status='partial',summary=summary-'channels' where id=rid;
  assert sync_prepare_daily_input(day,true,false)->>'state'='failed';
  update octp_scrape_runs set summary='{"collection_schedule":"daily","channels":["news","show"],"write_supabase":true,"written":3}' where id=rid;
  insert into octp_scrape_tasks values(rid,'show','failed');
  r:=sync_prepare_daily_input(day,false,true);
  assert r->'item_ids'='["a","b"]' and r->'failed_channels'='["show"]';
  assert (select count(*) from raw_items)=0;
  perform sync_prepare_daily_input(day,true,false);
  assert (select raw_body from items_content_test where item_id='a')=E'Full body\n\nTop comments:\n- A: Comment';
  assert (select source_name from raw_items_test where id='a')='News';
  assert (select raw_body from items_content_test where item_id='b')='Another';
  update items_content_test set enriched_body='existing' where item_id='a';
  perform sync_prepare_daily_input(day,true,false);
  assert (select enriched_body from items_content_test where item_id='a')='existing';
  update sync_daily_sources set enabled=false where sub_source_type='news';
  r:=sync_prepare_daily_input(day,true,false);
  assert (select source_name from raw_items_test where id='a')='Show HN';
  assert (select enriched_body from items_content_test where item_id='a') is null;
  update raw_items_test set snapshot_date=day+1 where id='b';
  update octp_raw_item_observations set title='Should roll back' where sub_source_type='show' and id='a';
  begin
    perform sync_prepare_daily_input(day,true,false);
    raise exception 'Stale projection succeeded';
  exception when raise_exception then
    if sqlerrm not like 'Newer projected inputs%' then raise; end if;
  end;
  assert (select title from raw_items_test where id='a')='Same link';
  assert (select count(*) from raw_items)=0;
end $$;
