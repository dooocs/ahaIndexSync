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
    res=test('/daily-review')
    return (res.status_code in (200,204) and res.headers.get('access-control-allow-origin')==origin
        and test('/daily-review','POST').status_code in (401,403)
        and test('/daily-review','POST','https://example.org').status_code==403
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
    print('Check format',*[baseline.startswith(k) for k in (b'ESZIP',b'--',b'//',b'import',b'function',b'var ',b'{',b'Deno',b'export')])
    print('Check encoding',baseline.count(b'\0')>0,b'Content-Disposition' in baseline,b'index.ts' in baseline,b'file://' in baseline,b'base64' in baseline)
    print('Check old sources',baseline.find(prev),baseline.find(prev.strip()),baseline.find(prev[:100]),baseline.find(prev[-100:]),baseline.count(b'handleCommunity'),baseline.count(b'Deno.serve'))
    print('Check inherited paths',*[item in baseline for item in (b'/dark-room',b'/blog',b'/people-photos',b'/daily-review',b'handleFeed',b'handleMeet')])
    print('Check token overlap',sum(line in baseline for line in prev.splitlines()),len(prev.splitlines()))
    print('Check source type',len(baseline),b'handleBlog' in baseline,b'handlePeoplePhotos' in baseline,b'authorizeSiteOwner' in baseline,b'handleCommunity' in baseline)
    if normalize(baseline)==normalize(nextcode):
        assert probe()
        print('Check already current')
        return
    if normalize(baseline)!=normalize(prev):
        import difflib
        diff=list(difflib.SequenceMatcher(None,normalize(prev).splitlines(),normalize(baseline).splitlines(),autojunk=False).get_opcodes())
        print('Check differences',[(op,i,j,k,l) for op,i,j,k,l in diff if op!='equal'][:6])
    assert normalize(baseline)==normalize(prev)
    assert b'handleDailyReview' not in baseline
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
