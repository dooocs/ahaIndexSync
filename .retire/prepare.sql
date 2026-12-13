begin;
set local lock_timeout='5s';
select pg_advisory_xact_lock(612130601);
do $prepare$
declare
 r lifecycle.reviews; p jsonb; papers text[]; candidates text[]; selection text[]; online text[];
begin
 select * into strict r from lifecycle.reviews order by started desc limit 1 for update;
 p:=r.report#>'{choices,standard}';
 if (r.state='warming' and r.report->>'state'='warming' and r.id::text=r.report->>'id'
   and r.day=date '2026-12-13' and r.day=(now() at time zone 'Asia/Shanghai')::date
   and r.started>now()-interval '45 minutes' and r.report->>'rule'='https://www.amazingindex.com/web/final/ga4-events/v6'
   and r.report->>'start'='2026-09-13' and r.report->>'end'='2026-12-11'
   and r.report->>'inventory'=lifecycle.fingerprint()
   and r.report->'missing'='["2026-12-12","2026-12-11"]'::jsonb
   and r.report->'errors'='[]'::jsonb and r.report#>'{sources,ga4,issues}'='[]'::jsonb
   and r.report#>'{sources,user_events,issues}'='[]'::jsonb
   and not exists(select from lifecycle.reviews where report ? 'paper_retirement' and
     (report#>>'{paper_retirement,closed_at}' is null or report#>>'{paper_retirement,outcome}' is distinct from 'failed'))
   and (select count(*) from jsonb_object_keys(r.snapshot))=90
   and (select bool_and(r.snapshot ? (date '2026-09-13'+i)::text) from generate_series(0,89) i)
   and p->'blocked'='false'::jsonb and p->'empty'='[]'::jsonb and p->'dates'='{}'::jsonb
   and p->'ids'=r.report#>'{choices,inclusive,ids}'
   and not exists(select from lifecycle.batches where state in ('approved','deploying') or review=r.id)
   and exists(select from public.sync_daily_sources s join public.octp_scraper_configs c using(sub_source_type)
     where s.sub_source_type='huggingface_papers' and s.source_name='HuggingFace Papers'
     and s.content_type='hf_papers' and not s.enabled and not c.enabled)
   and exists(select from public.published_edition_items)
   and not exists(select from public.daily_release_guard where kind='daily')) is not true
 then raise exception 'review preflight failed'; end if;
 create temporary table reviewed_sources on commit drop as
 select d.processed_item_id::text pid,
   bool_and(coalesce(d.source_name='HuggingFace Papers' and lower(d.content_type)='hf_papers', false)) papers_only,
   bool_or(coalesce(d.source_name='HuggingFace Papers' or lower(d.content_type)='hf_papers',false)) papers_any,
   bool_and(lower(regexp_replace(coalesce(d.source_name,''),'[[:space:]_-]+','','g'))='hackernews') hn_only
 from public.published_display_items d group by d.processed_item_id;
 select array_agg(pid order by pid collate "C"),array_agg(pid order by pid collate "C") filter(where papers_only)
 into online,papers from reviewed_sources;
 if online is distinct from array(select x->>'id' from jsonb_array_elements(r.report->'items') x order by (x->>'id') collate "C")
 or coalesce(cardinality(papers),0)=0 or exists(select from reviewed_sources where papers_only<>papers_any)
 then raise exception 'source inventory mismatch'; end if;
 candidates:=array(select jsonb_array_elements_text(p->'ids'));
 if candidates is distinct from array(select x->>'id' from jsonb_array_elements(r.report->'items') x where x->>'decision'='OFFLINE_CANDIDATE' order by (x->>'id') collate "C")
 or not exists(select from reviewed_sources where hn_only and pid=any(candidates))
 then raise exception 'candidate list changed'; end if;
 selection:=array(select pid from reviewed_sources where papers_only or pid=any(candidates) order by pid collate "C");
 if not exists(select from lifecycle.reviews prior join lifecycle.batches b on b.review=prior.id
    where prior.day=r.day and b.operation='offline' and b.state='failed' and b.ids=selection
      and prior.report#>>'{paper_retirement,outcome}'='failed' and prior.report#>>'{paper_retirement,closed_at}' is not null
      and prior.report#>'{paper_retirement,papers}'=to_jsonb(papers)
      and prior.report->>'inventory'=r.report->>'inventory' and prior.report->>'rule'=r.report->>'rule')
 then raise exception 'retry list changed'; end if;
 if cardinality(selection)>=cardinality(online) or exists(select from public.published_edition_items where processed_item_id::text=any(selection))
 then raise exception 'visible articles touched'; end if;
 if (select count(*) from jsonb_array_elements(r.report->'items') x
   join lifecycle.articles a on a.pid=x->>'id' join reviewed_sources s on s.pid=a.pid
   where a.pid=any(selection) and x->>'scope'='standalone' and x->'dates'='[]'::jsonb and x->>'published'='true'
   and a.first_public is not null and not a.manual_keep and a.offline_batch is null
   and (s.papers_only or (s.hn_only and x->>'decision'='OFFLINE_CANDIDATE'
       and a.first_public<=(r.report->>'end')::date-28
       and (a.last_click is null or a.last_click<(r.report->>'start')::date)
       and (x->>'clicks')::int=0 and (x->>'recheck_clicks')::int=0
       and (x->>'impressions')::int>0 and x->>'recheck_impressions'=x->>'impressions'
       and (x->>'ga4_views')::int between 0 and 9 and (x->>'ga4_engaged')::boolean is false
       and (x->>'site_clicks')::int=0 and (x->>'original_clicks')::int=0)))
   <>cardinality(selection) then raise exception 'protection or scope conflict'; end if;
 -- Only the named, disabled channel is retired by source. Keep all readings and original decisions.
 -- No owner identity, approval or publishing job is created by this transaction.
 update lifecycle.reviews set state='ready',report=jsonb_set(jsonb_set(r.report,'{choices,inclusive,blocked}','true'),
   '{choices,standard}',p||jsonb_build_object('ids',selection,'standalone_count',cardinality(selection))) ||
   jsonb_build_object('paper_retirement',jsonb_build_object(
   'reason','One approved waiting-period exception and retirement of the disabled huggingface_papers source',
   'original_choices',r.report->'choices','papers',papers,'selection',selection,
   'granted_at',clock_timestamp(),'workflow','RUN_ID','original_state',r.state,'expires_on',r.day))
 where id=r.id and state='warming';
 if not found then raise exception 'review changed'; end if;
 -- BIND_REVIEW
end $prepare$;
commit;
