import hashlib, json, os, sys, time
from pathlib import Path
import requests
url=os.environ['BASE'].rstrip('/')
assert url=='https://spb-bp1i9c0v2h0d8a82.supabase.opentrust.net'

key=os.environ['KEY']
def call(phase,path,method='GET',**opts):
    r=requests.request(method,url+path,allow_redirects=False,timeout=65,headers={'apikey':key},**opts)
    print('Check',phase,r.status_code,flush=True)
    return r
def sql(phase,query):
    r=call(phase,'/pg/query','POST',json={'query':query})
    if not r.ok:
        for issue in ['permission denied','read-only transaction','already exists','syntax error','must be owner','not authorized','does not exist','timeout','not allowed','reviewed set changed','preflight not eligible','article protected','concurrent review','release state changed','invalid input']:
            if issue in r.text.lower(): print('Check SQL:',issue)
    assert r.status_code==200
    return r.json()

try:
    run=os.environ['GITHUB_RUN_ID']
    assert run.isdigit()
    sql('audit committed batch and close waiting waiver',"""
begin;
set local lock_timeout='4s';
select pg_advisory_xact_lock(612130601);
do $close$
declare r lifecycle.reviews; b lifecycle.batches; actual text; result text;
begin
 select * into strict r from lifecycle.reviews where report#>>'{release_waiver,workflow}'='49102910650'
  and report#>>'{release_waiver,plan_sha256}'='d74a6f4ed8976b2be9f169c3abab9dc49994c9b16b28fc5a84d73df2eb52050b' and day=date '2026-12-13' for update;
 if r.state<>'ready' or r.report->>'state' is distinct from 'warming' or exists(select from lifecycle.batches where state in ('approved','deploying')) then raise exception 'release state changed'; end if;
 select * into b from lifecycle.batches where review=r.id and operation='offline' order by created desc limit 1;
 result:=coalesce(b.state,'unused');
 if result <> 'applied' then raise exception 'release state changed'; end if;
 if result='applied' then
  if b.choice<>'standard' or cardinality(b.empty_days)>0 or b.ids<>array(select jsonb_array_elements_text(r.report#>'{choices,standard,ids}'))
    then raise exception 'reviewed set changed'; end if;
  select encode(sha256(convert_to(string_agg(pid,',' order by pid collate "C"),'UTF8')),'hex')
  into actual from lifecycle.articles where offline_batch=b.id;
  if actual is distinct from r.report#>>'{release_waiver,plan_sha256}' or exists
    (select 1 from public.published_display_items where processed_item_id::text=any(b.ids)) or exists
    (select from public.daily_release_guard where kind in ('daily','deploying'))
  then raise exception 'reviewed set changed'; end if;
 end if;
 update lifecycle.reviews set state=r.report->>'state',
   report=jsonb_set(jsonb_set(r.report,'{choices,inclusive,blocked}',r.report#>'{release_waiver,original_inclusive_blocked}'),
    '{release_waiver}',(r.report->'release_waiver')||jsonb_build_object('closed_at',clock_timestamp(),'outcome',result,'batch',b.id))
 where id=r.id;
end $close$;
commit;
""".replace('RUNID',run))
    print('Check transaction complete')
except Exception as e:
    print('Check stopped',type(e).__name__)
    sys.exit(1)
