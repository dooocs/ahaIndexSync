-- Run in an isolated migrated PostgreSQL database.
begin;
do $$
declare
  first_day date := (now() at time zone 'Asia/Shanghai')::date;
  receipt jsonb;
  today jsonb;
  donor_id text;
begin
  assert not has_table_privilege('anon','public.sync_break_calendar','select');
  assert not has_function_privilege('authenticated','public.sync_plan_break_week(date)','execute');
  assert has_function_privilege('anon','public.sync_today_break()','execute');
  receipt := public.sync_plan_break_week(first_day);
  assert jsonb_array_length(receipt) = 7;
  assert not exists(select from jsonb_array_elements(receipt) r where r->>'status' <> 'shortage');

  insert into public.octp_break_assets(id,channel_id,kind,src,source_url,caption,credit,license,license_url)
  select md5(kind||i),c.id,kind,
         'https://www.amazingindex.com/media/daily-break/'||repeat(md5(kind||i),2)||'.jpg',
         'https://example.org/fixture/'||kind||i,'Fixture '||kind||i,'Test author','Fixture',
         'https://example.org/fixture/terms'
    from (values ('portrait'),('pet')) s(kind)
    join public.octp_scraper_configs c on c.sub_source_type='daily_break_'||kind
    cross join generate_series(1,8) i;
  receipt := public.sync_plan_break_week(first_day);
  assert not exists(select from jsonb_array_elements(receipt) r where r->>'status' <> 'planned');
  receipt := public.sync_plan_break_week(first_day);
  assert not exists(select from jsonb_array_elements(receipt) r where r->>'status' <> 'retained');
  assert (select count(distinct portrait_id)=7 and count(distinct pet_id)=7 and count(distinct joke_id)=7
            from public.sync_break_editions where is_current);
  today := public.sync_today_break();
  assert today->>'edition_date'=first_day::text and today->>'revision'='1';
  assert public.sync_ack_break(first_day,1);
  assert not public.sync_ack_break(first_day+1,1);

  perform set_config('request.jwt.claims','{"sub":"e3bffb6b-3a56-4c40-b47f-8bcb2de7916a"}',true);
  select id into strict donor_id from public.sync_break_available where kind='pet';
  assert public.sync_edit_break(first_day,1,'pet',donor_id)=2;
  assert not exists(select from public.sync_break_available where id=today->'pet'->>'id');
  assert not public.sync_ack_break(first_day,1);
  assert public.sync_withdraw_break_photo(donor_id)=array[first_day];
  assert public.sync_today_break() is null;
  assert not public.sync_ack_break(first_day,2);
  assert (select count(*)=6 from public.sync_break_calendar where ready);
end $$;
rollback;
