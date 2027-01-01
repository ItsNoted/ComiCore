import os,io,json,zipfile,threading,time,email.utils,urllib.request,urllib.error,http.cookiejar,sqlite3
import gcd_local
from PIL import Image
import server,downloads,bundle_import,source_releases,getcomics
stamp=email.utils.formatdate(time.time(),usegmt=True)
rows=[('Fixture Saga #1 (2026)','fixture-saga-1-2026','0-day'),('Fixture Saga #2 (2026)','fixture-saga-2-2026','non-0-day'),('Fixture Saga Vol. 1 (TPB) (2026)','fixture-saga-tpb-2026','non-0-day'),('Fixture Saga #1 – 3 (2026)','fixture-saga-pack-2026','non-0-day')]
xml=('<rss><channel>'+''.join(f'<item><title>{t}</title><link>https://getcomics.org/marvel/{p}/</link><category>{tag}</category><pubDate>{stamp}</pubDate></item>' for t,p,tag in rows)+'</channel></rss>').encode()
items=source_releases.parse(xml);assert [i['kind'] for i in items]==['issue','issue','collection','bundle']
source_releases.CACHE.write_text(json.dumps(dict(updated=int(time.time()),channel=source_releases.FEED,channels=list(source_releases.FEEDS),items=items[:2],extras=items[2:])))
def comic(n,series='Fixture Saga',pub='Marvel'):
 b=io.BytesIO();im=io.BytesIO();Image.new('RGB',(120,180),'orange').save(im,'JPEG')
 with zipfile.ZipFile(b,'w') as z:
  z.writestr('page1.jpg',im.getvalue());z.writestr('ComicInfo.xml',f'<ComicInfo><Series>{series}</Series><Number>{n}</Number><Year>2026</Year><Volume>2026</Volume><Publisher>{pub}</Publisher></ComicInfo>')
 return b.getvalue()
folder=server.ROOT/'Marvel'/'Fixture Saga (2026)';folder.mkdir(parents=True);(folder/'Fixture Saga Issue 001 (2026).cbz').write_bytes(comic(1));server.init_coverage();server.make_index()
collection,bundle=items[2:]
with sqlite3.connect(gcd_local.INDEX) as c:
 c.executescript("CREATE TABLE series(id INTEGER,name TEXT,publisher TEXT,publisher_key TEXT,normalized TEXT,year INTEGER,year_uncertain INTEGER,current INTEGER,issue_count INTEGER);CREATE TABLE issue(id INTEGER,series_id INTEGER,number TEXT,key_date TEXT,on_sale_date TEXT,on_sale_uncertain INTEGER,title TEXT);")
 c.execute("INSERT INTO series VALUES(91,'Fixture Saga','Marvel','marvel','fixturesaga',2026,0,0,3)")
 for n in (1,2,3):c.execute("INSERT INTO issue VALUES(?,91,?,'2026-01-01','2026-01-01',0,'')",(n,str(n)))
payload=io.BytesIO()
with zipfile.ZipFile(payload,'w') as z:
 z.writestr('Fixture Saga #1 (2026).cbz',comic(1));z.writestr('Fixture Saga #2 (2026).cbz',comic(2));z.writestr('Missing Saga #1 (2026).cbz',comic(1,'Missing Saga'))
fixtures={collection['page']:('collection',comic(1,'Fixture Saga Vol. 1')),bundle['page']:('bundle',payload.getvalue())}
def html(i,key):return f'<h1>{i["title"]}</h1><p>{i["title"]} Language: English | Year: 2026</p><a href="/dls/{key}">Download Now</a>'
page=getcomics.Page();page.feed(html(collection,'collection'));assert source_releases.extra_direct(page,collection)=='https://getcomics.org/dls/collection'
page=getcomics.Page();page.feed(html(collection,'collection')+'<a href="/dls/other">Download Now</a>');assert source_releases.extra_direct(page,collection) is None
getcomics.fetch=lambda p:html(next(i for i in items if i['page']==p),fixtures[p][0])
getcomics.pause_until=lambda:0
assert source_releases.check_bundle(bundle)=='matched'
class Response(io.BytesIO):
 status=200
 def __init__(self,b):super().__init__(b);self.length=len(b)
 def getheader(self,k,default=None):return {'Content-Type':'application/zip','Content-Length':str(self.length)}.get(k,default)
class Connection:
 def close(self):pass
by_url={'https://getcomics.org/dls/'+k:v for k,v in fixtures.values()}
downloads.connect=lambda u,*args:(Connection(),Response(by_url[u]))
downloads.start_workers()
listen=server.ThreadingHTTPServer(('127.0.0.1',18872),server.Handler);threading.Thread(target=listen.serve_forever,daemon=True).start()
base='http://127.0.0.1:18872';client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def post(path,d):return json.load(client.open(urllib.request.Request(base+path,data=json.dumps(d).encode(),headers={'Origin':base,'Content-Type':'application/json'}),timeout=15))
post('/api/setup/password',{'password':'fixture-only-password'});post('/api/setup/finish',{})
def wait_job(i):
 j=post('/api/source-releases/download',{'page':i['page']});assert j.get('id'),j
 for _ in range(100):
  r=next(x for x in downloads.list_jobs() if x['id']==j['id']);
  if r['status'] in ('complete','failed'):return r
  time.sleep(.05)
 raise AssertionError('Job timeout')
try:post('/api/source-releases/download',{'page':collection['page']});raise AssertionError('Collection unexpectedly downloadable')
except urllib.error.HTTPError as e:assert e.code==422,e.code
assert all(i['page']!=collection['page'] for i in server.source_feed()['extras'])
# Exercise a real native installation with automatic background workers enabled.
mode={key:os.environ.pop(key,None) for key in ('COMICS_MANUAL_ONLY','COMICS_TEST_MANUAL_ONLY')}
assert server.source_feed()['downloads_enabled']
seed=server.DATA/'discover-seed.json'
seed.write_text('{}')
try:
 assert not server.source_feed()['downloads_enabled']
 try:post('/api/source-releases/download',{'page':bundle['page']});raise AssertionError('Seed preview download unexpectedly enabled')
 except urllib.error.HTTPError as e:assert e.code==404,e.code
finally:seed.unlink()
assert server.source_feed()['downloads_enabled']
# A selected release must never recompute the whole Discover feed.
# The reserve may have a listing only in the search cache, not in RSS.
source_releases.remember_search([bundle])
feed=source_releases.read()
source_releases.CACHE.write_text(json.dumps({**feed,'extras':[collection]}))
assert any(i['page']==bundle['page'] for i in server.source_feed()['extras'])
original_feed=server.source_feed
calls=[]
def targeted_feed(raw=None):
 assert raw is not None,'Download recalculated the full feed'
 assert len(raw.get('items',[]))+len(raw.get('extras',[]))<=1
 calls.append(raw)
 return original_feed(raw)
server.source_feed=targeted_feed
try:b=wait_job(bundle)
finally:server.source_feed=original_feed
assert len(calls)==1 and calls[0]['extras']==[bundle],calls
for key,value in mode.items():
 if value is not None:os.environ[key]=value
print('Bundle counts',b.get('bundle_result'));assert b['status']=='complete' and not b['filed'] and b['bundle_result']['counts']=={'duplicate':1,'imported':1,'unmatched':1},b
assert (downloads.OUT/b['filename']).is_file();assert len(list(folder.glob('*.cbz')))==2
bad=io.BytesIO()
with zipfile.ZipFile(bad,'w') as z:z.writestr('../escape.cbz',comic(3))
try:
 with zipfile.ZipFile(bad) as z:bundle_import.validate_members(z)
 raise AssertionError('Unsafe path allowed')
except ValueError:pass
try:post('/api/bundles/import',{});raise AssertionError('Unwanted upload endpoint still present')
except urllib.error.HTTPError as e:assert e.code in (400,404,422),e.code
print('PASS: collection not downloadable; verified bundle queue, retained unmatched archive, duplicate and unsafe-path protection; no manual upload endpoint.')
