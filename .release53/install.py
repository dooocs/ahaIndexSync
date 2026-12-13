import hashlib, json, os, sys, time
from pathlib import Path
import requests
url=os.environ['BASE'].rstrip('/')
assert url=='https://spb-bp1i9c0v2h0d8a82.supabase.opentrust.net'
edge='/api/edge-api/v1/projects/default/functions'
key=os.environ['KEY']
def call(phase,path,method='GET',**opts):
    r=requests.request(method,url+path,allow_redirects=False,timeout=65,headers={'apikey':key},**opts)
    print('Check',phase,r.status_code,flush=True)
    return r
def sql(phase,query):
    r=call(phase,'/pg/query','POST',json={'query':query})
    if not r.ok:
        for issue in ['permission denied','read-only transaction','already exists','syntax error','must be owner','not authorized','does not exist','timeout','not allowed']:
            if issue in r.text.lower(): print('Check SQL:',issue)
    assert r.status_code==200
    return r.json()
def main():
    f=call('function registry',edge)
    if f.status_code==200:
        rows=f.json()
        if isinstance(rows,dict): rows=rows.get('data',rows.get('functions',[]))
        for row in rows:
            if row.get('slug')=='meet-api' or row.get('name')=='meet-api':
                print('Check existing gateway',row.get('verify_jwt') is False,str(row.get('version')).isdigit(),row.get('status')=='ACTIVE',flush=True)
        call('metadata',edge+'/meet-api')
        call('source',edge+'/meet-api/body')
    check=sql('owner and deployed inventory',"""select
       to_regnamespace('lifecycle') is null fresh,
       exists(select from public.site_owner o join auth.users u on u.id=o.user_id where o.singleton and u.email_confirmed_at is not null
         and not coalesce(u.is_anonymous,false) and (u.banned_until is null or u.banned_until<=now())) binding,
       to_regprocedure('public.site_admin_authorize(uuid)') is not null guard,
       (select count(*)>0 from public.display_items) populated""")
    assert isinstance(check,list) and len(check)==1
    assert all(check[0][k] is True for k in ('binding','guard','populated'))
    if check[0]['fresh']:
        p=Path('supabase/migrations/20261213060000_daily_lifecycle.sql').read_bytes()
        assert hashlib.sha256(p).hexdigest()=='958194a4e03969da6c7d66f8688d23310c88fc5314ce0113bd1f7d09c4f21bda'
        sql('migration','SET lock_timeout = \'4s\';\n'+p.decode())
    test=sql('published views, grants and review guard',"""select
      (select count(*) from public.published_display_items)=(select count(*) from public.display_items) intact,
      (select count(*) from public.published_edition_items)>0 cards,
      not exists(select from lifecycle.hidden) visible,
      not has_function_privilege('authenticated','public.daily_owner_action(uuid,text,jsonb)','EXECUTE') closed,
      not has_table_privilege('anon','public.daily_release_guard','SELECT') private,
      has_function_privilege('service_role','public.daily_record_review(jsonb,jsonb)','EXECUTE') job,
      has_table_privilege('service_role','public.published_display_items','SELECT') builds""")
    assert all(v is True for v in test[0].values())
    print('Check migration validated')
try:
    main()
except Exception as exc:
    import traceback
    print('Check stopped',type(exc).__name__,[x.lineno for x in traceback.extract_tb(exc.__traceback__) if x.filename==__file__])
    sys.exit(1)
