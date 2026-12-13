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
import io,zipfile,re
def load_source():
    r=call('edge source',edge+'/meet-api/body')
    assert r.status_code==200
    data=r.content
    if data.startswith(b'ESZIP'):
        found=[]
        for m in re.finditer(rb'"sourcesContent"\s*:\s*',data):
            try:
                values=json.JSONDecoder().raw_decode(data[m.end():].decode('utf-8','replace'))[0]
                found.extend(s.encode() for s in values if isinstance(s,str) and 'handleCommunity' in s and 'handleBlog' in s)
            except ValueError: pass
        print('Check map',len(found),data.count(b'sourcesContent'))
        if len(found)==1: return found[0]
        for marker in (b'// src/lib/blog-content.ts', b'var BLOG_MEDIA_BUCKET', b'const BLOG_MEDIA_BUCKET'):
            pos=data.find(marker)
            if pos>0 and pos<len(data)//2:
                print('Check compiled length',pos,data.find(b'\0',pos)-pos)
                break
        raise ValueError()
    if data.startswith(b'PK'):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            matches=[n for n in z.namelist() if n.endswith('index.ts')]
            assert len(matches)==1
            return z.read(matches[0])
    if data.startswith(b'{'):
        o=r.json()
        if 'content' in o: return o['content'].encode()
        if 'files' in o and len(o['files'])==1: return o['files'][0]['content'].encode()
        print('Check structured response')
    return data
def normalize(b):
    return re.sub(rb'(?m)^\s*//[^\n]*\n',b'',b.replace(b'\r\n',b'\n')).strip()
def deploy(bundle):
    meta={'entrypoint_path':'index.ts','name':'meet-api','verify_jwt':False}
    r=call('bundle deploy',edge+'/deploy?slug=meet-api','POST',data={'metadata':json.dumps(meta)},files={'file':('index.ts',bundle,'application/typescript')})
    assert r.status_code in (200,201,202)
def probe():
    origin='https://admin.amazingindex.com'
    endpoint=url+'/functions/v1/meet-api'
    def test(path,method='OPTIONS',site=origin):
        return requests.request(method,endpoint+path,headers={'Origin':site},allow_redirects=False,timeout=16)
    needed={'authorization','apikey','x-community-authorization','content-type'}
    res=requests.options(endpoint+'/daily-review',headers={'Origin':origin,'Access-Control-Request-Method':'POST','Access-Control-Request-Headers':','.join(sorted(needed))},allow_redirects=False,timeout=16)
    anonymous=test('/daily-review','POST')
    forbidden=test('/daily-review','POST','https://example.org')
    allowed={s.strip().lower() for s in res.headers.get('access-control-allow-headers','').split(',')}
    return (res.status_code in (200,204) and res.headers.get('access-control-allow-origin') in (origin,'*')
        and needed<=allowed and 'POST' in res.headers.get('access-control-allow-methods','')
        and anonymous.status_code==401 and 'no-store' in anonymous.headers.get('cache-control','')
        and forbidden.status_code==403 and forbidden.json().get('error')=='origin_denied'
        and test('/blog','OPTIONS','https://www.amazingindex.com').status_code in (200,204))
def main():
    prev=Path('previous.ts').read_bytes()
    nextcode=Path('website.ts').read_bytes()
    assert hashlib.sha256(prev).hexdigest()=='7d1d1cfd8829c1388c92fea3e6a10e6dd73047617ed1ea6b534da8bbf8d04680'
    assert hashlib.sha256(nextcode).hexdigest()=='3e26e32adf093bd56bcf8819332a48911d0213df92d0504ca94ddd3414c65d73'
    rows=call('gateway',edge).json()
    current=next(r for r in rows if r.get('slug')=='meet-api')
    assert current['verify_jwt'] is False and current['status']=='ACTIVE'
    report=sql('review and inventory readback',"""with r as (select * from lifecycle.reviews order by started desc limit 1)
      select state='warming' as warming,
      day=(now() at time zone 'Asia/Shanghai')::date as current_day,
      (select count(*) from jsonb_object_keys(snapshot))=90 as complete,
      jsonb_array_length(report->'missing')=2 as needs_days,
      (report->'choices'->'standard'->>'blocked')::boolean is false as scoped,
      report->>'inventory'=lifecycle.fingerprint() as intact,
      not exists(select from lifecycle.hidden) as visible,
      not exists(select from lifecycle.batches) as no_release,
      (select string_agg(pid,',' order by pid collate "C") from jsonb_array_elements_text(report->'choices'->'standard'->'ids') pid) as plan
      from r""")[0]
    plan=report.pop('plan')
    print('Check snapshot',*[v is True for v in report.values()])
    print('Check previous candidate match',hashlib.sha256((plan or '').encode()).hexdigest()=='d74a6f4ed8976b2be9f169c3abab9dc49994c9b16b28fc5a84d73df2eb52050b')
    baseline=load_source()
    if b'handleDailyReview' in baseline:
        assert normalize(baseline[baseline.index(b'async function handleDailyReview('):])==normalize(nextcode[nextcode.index(b'async function handleDailyReview('):])
        assert probe()
        print('Check already current')
        return
    # Keep deployed modules (including blog) byte for byte. The reviewed PR only
    # adds a handler, a routing branch and an export inside the shared entry point.
    assert b'handleDailyReview' not in baseline
    assert b'/daily-review' not in baseline
    hook=b'if (typeof Deno !== "undefined") Deno.serve('
    guard=b'async function authorizeSiteOwner('
    for sig in (hook,guard,b'async function handleCommunity(',b'async function handleDarkRoom('):
        assert baseline.count(sig)==prev.count(sig)==1
        print('Check reviewed handler',normalize(baseline[baseline.index(sig):])==normalize(prev[prev.index(sig):]))
    assert normalize(baseline[baseline.index(guard):])==normalize(prev[prev.index(guard):])
    assert baseline[baseline.index(hook):].strip()==prev[prev.index(hook):].strip()
    assert nextcode[:nextcode.index(b'async function handleDailyReview(')]==prev[:prev.index(hook)]
    nextcode=baseline[:baseline.index(hook)]+nextcode[nextcode.index(b'async function handleDailyReview('):]
    assert len(nextcode.strip())-len(baseline.strip())==1788
    assert nextcode.count(b'Deno.serve(')==1
    assert len(sql('site and review database',"""select 1 from public.daily_release_guard where kind='schema' and value='1'"""))==1
    deploy(nextcode)
    for _ in range(12):
        time.sleep(5)
        try:
            if probe() and normalize(load_source())==normalize(nextcode):
                print('Check deployed and verified')
                return
        except Exception:
            pass
    if normalize(load_source())==normalize(nextcode):
        deploy(baseline)
        print('Check restored previous bundle')
    raise RuntimeError()

try:
    main()
except Exception as exc:
    import traceback
    print('Check stopped',type(exc).__name__,[x.lineno for x in traceback.extract_tb(exc.__traceback__) if x.filename==__file__])
    sys.exit(1)
