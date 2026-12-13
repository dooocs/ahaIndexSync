-- Isolated DB only, after the migration. Use the service role.
do $$
declare ctx jsonb; rid uuid:=gen_random_uuid(); bid uuid; owner_id uuid; fake jsonb;
begin
 select user_id into strict owner_id from public.site_owner;
 if has_function_privilege('authenticated','public.daily_release(uuid,text)','execute')
    or has_table_privilege('anon','public.published_edition_items','select') then raise exception 'grants'; end if;
 if (select count(*) from public.published_edition_items)<>4 then raise exception 'initial visible'; end if;
 begin
  perform public.daily_owner_action(gen_random_uuid(),'report','{}');
  raise exception 'owner required';
 exception when insufficient_privilege then null; end;
 perform public.daily_start_review(rid);
 ctx:=public.daily_review_context();
 select jsonb_object_agg(current_date-i,'{}'::jsonb) into fake from generate_series(0,89) i;
 perform public.daily_record_review(jsonb_build_object('id',rid,'run_day',(now() at time zone 'Asia/Shanghai')::date,
  'inventory',ctx->>'inventory','end',current_date,'start',current_date-89,
  'state','ready','items',(select jsonb_agg(x||jsonb_build_object('first_public',current_date-91)) from jsonb_array_elements(ctx->'items') x),
  'choices','{"standard":{"blocked":false,"ids":["a"],"empty":["2026-01-01"]}}'::jsonb),fake);
 bid:=(public.daily_owner_action(owner_id,'approve',jsonb_build_object('review',rid))->>'batch')::uuid;
 perform public.daily_release(bid,'begin');
 if (select count(*) from public.published_edition_items)<>2 or exists(select from public.published_display_items where processed_item_id='a') then raise exception 'selection/hidden'; end if;
 perform public.daily_release(bid,'check');
 perform public.daily_release(bid,'commit');
 if not exists(select from public.daily_release_guard where kind='daily' and value='2026-01-01') then raise exception 'empty edition'; end if;
 bid:=(public.daily_owner_action(owner_id,'restore',jsonb_build_object('batch',bid))->>'batch')::uuid;
 perform public.daily_release(bid,'begin');
 perform public.daily_release(bid,'commit');
 if (select count(*) from public.published_edition_items)<>4 or (select count(*) from public.display_items)<>5 then raise exception 'restore'; end if;
 if jsonb_array_length(public.daily_owner_action(owner_id,'report','{}')->'history')<>2 then raise exception 'report'; end if;
 if (select count(*) from lifecycle.batches where state='applied')<>2 then raise exception 'audit'; end if;
end $$;
