begin;
set local lock_timeout='5s';
select pg_advisory_xact_lock(612130601);
do $finish$
declare r lifecycle.reviews; b lifecycle.batches; t jsonb; outcome text;
begin
 select * into strict r from lifecycle.reviews where report ? 'paper_retirement' and report#>>'{paper_retirement,closed_at}' is null and day=date '2026-12-13' for update;
 t:=r.report->'paper_retirement';
 if r.state<>'ready' or t ? 'closed_at' or t->>'original_state' is distinct from 'warming' or
    exists(select from lifecycle.batches where state in ('approved','deploying')) then raise exception 'pending release'; end if;
 select * into b from lifecycle.batches where review=r.id order by created desc limit 1;
 outcome:=coalesce(b.state,'unused');
 if outcome not in ('applied','unused','failed','cancelled') then raise exception 'unresolved batch'; end if;
 if outcome='applied' and (b.operation<>'offline' or b.choice<>'standard' or cardinality(b.empty_days)>0 or
    to_jsonb(b.ids) is distinct from t->'selection' or b.ids is distinct from
    array(select pid from lifecycle.articles where offline_batch=b.id order by pid collate "C")
    or exists(select from public.published_display_items where processed_item_id::text=any(b.ids))
    or exists(select from public.daily_release_guard where kind in ('daily','deploying')))
 then raise exception 'release verification failed'; end if;
 -- BIND_REVIEW
 update lifecycle.reviews set state=t->>'original_state',
 report=jsonb_set(jsonb_set(r.report,'{choices}',t->'original_choices'),'{paper_retirement}',
   t||jsonb_build_object('closed_at',clock_timestamp(),'outcome',outcome,'batch',b.id))
 where id=r.id;
end $finish$;
commit;
