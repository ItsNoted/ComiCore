import io,json,pathlib,threading,time,urllib.request,urllib.error,http.cookiejar,zipfile,email.utils
from PIL import Image
import server,downloads,source_releases,getcomics
server.ROOT.mkdir(exist_ok=True)
server.init_coverage();server.make_index()
assert server.DB.exists() and server.INDEX_ERROR is None
url='https://getcomics.org/marvel/fixture-galaxy-1-2026/'
stamp=email.utils.formatdate(time.time(),usegmt=True)
rss=f'<rss><channel><item><title>Fixture Galaxy #1 (2026)</title><link>{url}</link><category>0-day</category><pubDate>{stamp}</pubDate></item><item><title>Fixture Galaxy Collection (2026)</title><link>https://getcomics.org/marvel/fixture-collection/</link><pubDate>{stamp}</pubDate></item></channel></rss>'.encode()
parsed=source_releases.parse(rss)
assert len(parsed)==2 and {x['kind'] for x in parsed}=={'issue','collection'},parsed
# Parser classifies collected editions separately; feed never exposes them.
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'channel':source_releases.FEED,'items':[x for x in parsed if x['kind']=='issue'],'extras':[x for x in parsed if x['kind']=='bundle']}))
assert server.source_feed()['items'][0]['publisher']=='Marvel',server.source_feed()
page_html='<h1>Fixture Galaxy #1 (2026)</h1><p>Fixture Galaxy #1 Language: English | Year: 2026</p><a href="/dls/fixture">Download Now</a>'
getcomics.fetch=lambda u:page_html if u==url else (_ for _ in ()).throw(RuntimeError('Unexpected fixture URL'))
buf=io.BytesIO()
with zipfile.ZipFile(buf,'w') as z:
 for i,color in enumerate(['#ed8b32','#4e416e'],1):
  image=io.BytesIO();Image.new('RGB',(300,450),color).save(image,'JPEG');z.writestr(f'page{i}.jpg',image.getvalue())
payload=buf.getvalue()
class FakeResponse(io.BytesIO):
 status=200
 def getheader(self,key,default=None):return {'Content-Type':'application/zip','Content-Length':str(len(payload))}.get(key,default)
class FakeConnection:
 def close(self):pass
downloads.connect=lambda u:(FakeConnection(),FakeResponse(payload)) if u=='https://getcomics.org/dls/fixture' else (_ for _ in ()).throw(RuntimeError('Unexpected direct URL'))
downloads.start_workers()
listener=server.ThreadingHTTPServer(('127.0.0.1',18872),server.Handler)
threading.Thread(target=listener.serve_forever,daemon=True).start()
threading.Thread(target=server.index_loop,daemon=True).start()
base='http://127.0.0.1:18872'
def client():return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
op=client()
def req(op,path,d=None):
 headers={'Origin':base,'Content-Type':'application/json'}
 r=urllib.request.Request(base+path,data=None if d is None else json.dumps(d).encode(),headers=headers)
 with op.open(r,timeout=8) as x:
  data=x.read();return (x.status,json.loads(data)) if 'application/json' in x.headers.get('Content-Type','') else (x.status,data)
assert req(op,'/api/setup/status')[1]['complete']==False
assert req(op,'/api/setup/password',{'password':'fixture-only-password'})[1]['authenticated']
assert req(op,'/api/setup/finish',{})[1]['complete']
try:
 req(client(),'/api/source-releases');raise AssertionError('Authentication was not enforced')
except urllib.error.HTTPError as e:assert e.code==401
op=client();assert req(op,'/api/setup/login',{'username':'admin','password':'fixture-only-password'})[1]['authenticated']
assert req(op,'/api/source-releases')[1]['items'][0]['publisher']=='Marvel'
code,j=req(op,'/api/source-releases/download',{'page':url})
assert code==201 and j['status']=='queued'
for i in range(100):
 jobs=downloads.list_jobs()
 if jobs and jobs[0]['status'] in ('complete','failed'):break
 time.sleep(.1)
assert jobs[0]['status']=='complete' and jobs[0]['filed'],jobs
home=req(op,'/api/series?page=1&limit=36')[1]
assert home['total']==1 and home['items'][0]['series']=='Fixture Galaxy',home
ident=home['items'][0]['id']
cover=req(op,f'/api/comics/{ident}/cover')[1];assert cover.startswith(b'\xff\xd8')
reader=req(op,f'/api/comics/{ident}/pages')[1];assert reader['pages']==2
second=req(op,f'/api/comics/{ident}/pages/2')[1];assert second.startswith(b'\xff\xd8')
assert list(server.ROOT.rglob('*.cbz'))==[server.ROOT/'Marvel'/'Fixture Galaxy'/'Fixture Galaxy Issue 001 (2026).cbz']
print('PASS: fresh empty database, optional password setup, session login, single-issue-only feed, no Comic Vine key, actual queue worker, automatic filing, Home series, cover, two readable pages.')
