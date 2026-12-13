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
    baseline=load_source()
    print('Check source type',len(baseline),b'handleBlog' in baseline,b'handlePeoplePhotos' in baseline,b'authorizeSiteOwner' in baseline,b'handleCommunity' in baseline)
    if normalize(baseline)==normalize(nextcode):
        assert probe()
        print('Check already current')
        return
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
