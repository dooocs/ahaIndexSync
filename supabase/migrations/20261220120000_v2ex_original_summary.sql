-- Preserve full V2EX original post & subtles in daily projection,
-- seed the V2EX discussion summary prompt, and configure display metrics.
begin;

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
        'original_title',case when o.sub_source_type='v2ex' or o.context_content ? 'post_content' then nullif(btrim(o.title),'') end,
        'post_content',left(nullif(btrim(o.context_content->>'post_content'),''),8000),
        'subtles',case when jsonb_typeof(o.context_content->'subtles')='array' and jsonb_array_length(o.context_content->'subtles')>0
          then o.context_content->'subtles' end,
        'top_comments',o.context_content->'top_comments','related_repositories',o.context_content->'related_repositories',
        'web_search',o.context_content->'web_search','readme_excerpt',left(o.context_content->>'readme',800))) as extra,
      left(coalesce(nullif(concat_ws(E'\n\n',
        coalesce(nullif(btrim(o.context_content->>'original_content'),''),nullif(btrim(o.content),''),nullif(btrim(o.context_content->>'readme'),'')),
        case when comments.body is not null and coalesce(o.content,'') not like '%【热门讨论】%'
          then E'Top comments:\n'||comments.body end),''),o.title),12000) as raw_body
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

insert into public.prompt_templates (name, stage, template, model, temperature, max_retries, request_interval) values
(
  'enrich_v2ex_discussion',
  'enrich',
  E'你是 AI 日报的社区内容整理编辑。读者无法直接访问 V2EX，需要你把原帖正文（含附言）和社区回复完整整理成清晰、可独立阅读的站内摘要，让读者无需跳转 V2EX 即可掌握全貌。\n\n原帖标题：{original_title}\n日报标题：{processed_title}\n节点：{node}\n楼主：@{author}\n总回复数：{reply_count}\n\n【原帖与附言】\n{post_content}\n\n【精选回复】\n{replies_text}\n\n请输出 JSON，字段要求如下：\n\npost_summary:\n  - 1-2 段纯文本中文（100-260 字），忠实、完整地总结楼主原帖和附言说了什么\n  - 保留具体型号、配置、基准数据、功能列表、价格、踩坑过程或具体问题背景，不要空泛概括\n  - 如果楼主未写正文（仅标题发问），直接交代清楚标题提出的核心问题与语境即可\n  - 禁止使用 Markdown 符号（不要 ###、**、-）\n\npost_highlights:\n  - 2-5 条原帖要点，字符串数组，每条 15-45 字\n  - 提炼关键事实、数据、功能或核心诉求；若原帖无正文可返回空数组\n\ndiscussion_summary:\n  - 1 段纯文本中文（80-180 字），概括评论区的主流观点、核心共识、主要分歧和实用经验\n  - 忽略「分母+1」「参与一下」「哈哈」等灌水回复\n\nreply_highlights:\n  - 3-6 条最有价值的楼层观点/实测数据/解决方案，对象数组，每项含 author（用户名，不含 @）和 point（35-90 字中文提炼，保留具体参数、工具名或经验）\n  - 绝不收录无实质内容的灌水回复；若有效回复不足 3 条则按实际数量返回\n\nsentiment:\n  - positive / mixed / negative 三选一，反映评论区整体态度\n\ncore_debate:\n  - 一句话（40 字以内）概括帖子讨论最核心的焦点、共识或争议\n\nkey_resources:\n  - 帖子或评论中提到的值得关注的外部项目、工具、模型或文档，最多 5 条\n  - 每项含 name（名称）、url（仅保留明确出现的非 v2ex.com 外部链接，否则留空字符串）、note（25 字内说明）\n  - 没有则返回空数组\n\n只输出 JSON，不要任何额外解释。',
  'deepseek-flash',
  0.4,
  2,
  0.3
)
on conflict (name) do update set
  stage = excluded.stage,
  template = excluded.template,
  model = excluded.model,
  temperature = excluded.temperature,
  max_retries = excluded.max_retries,
  request_interval = excluded.request_interval;

insert into public.display_metrics_configs (content_type, metrics) values
(
  'v2ex_hot',
  '[{"label":"💬 回复","key":"replies","format":"number"},{"label":"🏷️ 节点","key":"node","format":"text"}]'::jsonb
)
on conflict (content_type) do update set
  metrics = excluded.metrics;

notify pgrst, 'reload schema';
commit;
