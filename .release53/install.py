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
    sql('scoped release waiver',"""
begin;
set local lock_timeout='4s';
select pg_advisory_xact_lock(612130601);
do $one$
declare r lifecycle.reviews; p jsonb; fingerprint text; decision_digest text; inventory_digest text; dates_digest text;
begin
 select * into strict r from lifecycle.reviews order by started desc limit 1 for update;
 p:=r.report#>'{choices,standard}';
 fingerprint:=lifecycle.fingerprint();
 if (r.state='warming' and r.day=date '2026-12-13' and r.day=(now() at time zone 'Asia/Shanghai')::date
     and r.started>now()-interval '45 minutes'
     and r.report->>'id'=r.id::text and r.report->>'state'='warming'
     and r.report->>'rule'='https://www.amazingindex.com/web/final/ga4-events/v5'
     and r.report->>'start'='2026-09-13' and r.report->>'end'='2026-12-11'
     and r.report->>'inventory'=fingerprint
     and r.report->'missing'='["2026-12-12","2026-12-11"]'::jsonb
     and r.report->'errors'='[]'::jsonb and r.report#>'{sources,ga4,issues}'='[]'::jsonb
     and r.report#>'{sources,user_events,issues}'='[]'::jsonb
     and not (r.report ? 'release_waiver')
     and (select count(*) from jsonb_object_keys(r.snapshot))=90
     and (select bool_and(r.snapshot ? (date '2026-09-13'+i)::text) from generate_series(0,89) i)
     and p->'blocked'='false'::jsonb and p->'empty'='[]'::jsonb
     and not exists(select 1 from lifecycle.batches)
     and not exists(select 1 from lifecycle.hidden)) is not true then
   raise exception 'preflight not eligible';
 end if;
 select encode(sha256(convert_to(string_agg(pid,',' order by pid collate "C"),'UTF8')),'hex')
  into decision_digest from jsonb_array_elements_text(p->'ids') pid;
 select encode(sha256(convert_to(string_agg(x->>'id',',' order by (x->>'id') collate "C"),'UTF8')),'hex')
  into inventory_digest from jsonb_array_elements(r.report->'items') x;
 select encode(sha256(convert_to(string_agg(k || ',' || (v->>0) || ',' || (v->>1),',' order by k collate "C"),'UTF8')),'hex')
  into dates_digest from jsonb_each(p->'dates') d(k,v);
 if decision_digest is distinct from 'd74a6f4ed8976b2be9f169c3abab9dc49994c9b16b28fc5a84d73df2eb52050b'
 or inventory_digest is distinct from '1af170a468c4500b007a06f1df15af2029bc375a7101bb03d7debc2ab8493e88'
 or dates_digest is distinct from '23999d12b6f63dfbb9c5fe95e4dc73aa5034aa16f76618816e1d9a07800730ab'
 then raise exception 'reviewed set changed'; end if;
 if (select count(*) from jsonb_array_elements(r.report->'items') x
     join lifecycle.articles a on a.pid=x->>'id'
     join jsonb_array_elements_text(p->'ids') as selected(pid) on selected.pid=a.pid
     where x->>'decision'='OFFLINE_CANDIDATE' and x->>'published'='true'
       and jsonb_array_length(x->'dates')>0 and a.first_public<=(r.report->>'end')::date-28
       and not a.manual_keep and a.offline_batch is null and (a.last_click is null or a.last_click<(r.report->>'start')::date)
       and (x->>'clicks')::int=0 and (x->>'recheck_clicks')::int=0
       and (x->>'impressions')::int>0 and x->>'recheck_impressions'=x->>'impressions'
       and (x->>'ga4_views')::int between 0 and 9 and (x->>'ga4_engaged')::boolean is false
       and (x->>'site_clicks')::int=0 and (x->>'original_clicks')::int=0)
       <>jsonb_array_length(p->'ids') then raise exception 'article protected'; end if;
 -- Scope this explicit operator waiver to the standard set of one real review.
 -- The collected state, missing days, snapshot and observations stay as recorded.
 -- No actor, approval or batch is generated here: the actual owner must approve in the UI.
 update lifecycle.reviews set state='ready',
 report=jsonb_set(r.report,'{choices,inclusive,blocked}','true'::jsonb) ||
  jsonb_build_object('release_waiver',jsonb_build_object(
    'reason','owner authorized one launch without the two prior daily snapshots',
    'scope','standard','grant_time',clock_timestamp(),'expires_on',r.day,
    'original_inclusive_blocked',r.report#>'{choices,inclusive,blocked}',
    'plan_sha256',decision_digest,'original_state',r.state,'workflow','RUNID'))
 where id=r.id and state='warming';
 if not found then raise exception 'concurrent review'; end if;
end $one$;
commit;
""".replace('RUNID',run))
    print('Check transaction complete')
except Exception as e:
    print('Check stopped',type(e).__name__)
    sys.exit(1)
