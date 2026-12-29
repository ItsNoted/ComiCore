import io, json, zipfile, threading, time, email.utils, urllib.request, urllib.error, http.cookiejar
from PIL import Image
import server,bundle_import,source_releases,getcomics
stamp=email.utils.formatdate(time.time(),usegmt=True)
def rss(rows):
 return ('<rss><channel>'+''.join(f'<item><title>{title}</title><link>https://getcomics.org/other-comics/{slug}/</link><category>{tag}</category><pubDate>{stamp}</pubDate></item>' for title,slug,tag in rows)+'</channel></rss>').encode()
a=('Fixture Saga #1 (2026)','fixture-saga-1-2026','0-day');b=('Fixture Saga #2 (2026)','fixture-saga-2-2026','non-0-day');c=('Fixture Saga Vol. 1 (TPB) (2026)','fixture-saga-tpb','non-0-day');d=('Fixture Saga #1 – 5 (2026)','fixture-saga-pack','non-0-day')
assert [x['kind'] for x in source_releases.parse(rss([a,b,c,d]))]==['issue','issue','collection','bundle']
class Response(io.BytesIO):
 def __init__(self,url,body):super().__init__(body);self.url=url;self.headers={'Content-Type':'application/rss+xml'}
class Opener:
 def open(self,req,timeout):
  url=req.full_url
  return Response(url,rss([a]) if '/0-day/' in url else rss([a,b,c,d]))
getcomics.OPENER=Opener();getcomics.pause_until=lambda:0
source_releases.time.sleep=lambda n:None
result=source_releases.refresh();assert len(result['items'])==2 and len(result['extras'])==1 and result['extras'][0]['kind']=='bundle', result
# Build tiny user-owned synthetic comic files, with real page image and ComicInfo.
def comic(n,series='Fixture Saga',pub='Marvel'):
 buf=io.BytesIO();img=io.BytesIO();Image.new('RGB',(120,180),'orange').save(img,'JPEG')
 with zipfile.ZipFile(buf,'w') as z:
  z.writestr('page1.jpg',img.getvalue());z.writestr('ComicInfo.xml',f'<ComicInfo><Series>{series}</Series><Number>{n}</Number><Year>2026</Year><Volume>2026</Volume><Publisher>{pub}</Publisher></ComicInfo>')
 return buf.getvalue()
folder=server.ROOT/'Marvel'/'Fixture Saga (2026)';folder.mkdir(parents=True);(folder/'Fixture Saga Issue 001 (2026).cbz').write_bytes(comic(1));server.init_coverage();server.make_index()
api=server.source_feed();assert len(api['items'])==2 and not api['extras'] # unverified bundle is not yet visible
listener=server.ThreadingHTTPServer(('127.0.0.1',18872),server.Handler);threading.Thread(target=listener.serve_forever,daemon=True).start()
base='http://127.0.0.1:18872';op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def req(path,data=None,typ='application/json',client=op):
 r=urllib.request.Request(base+path,data=data,headers={'Origin':base,'Content-Type':typ});return json.load(client.open(r,timeout=15))
req('/api/setup/password',b'{"password":"fixture-only-password"}');req('/api/setup/finish',b'{}')
raw=io.BytesIO()
with zipfile.ZipFile(raw,'w') as z:
 z.writestr('Fixture Saga #1 (2026).cbz',comic(1));z.writestr('Fixture Saga #2 (2026).cbz',comic(2));z.writestr('Missing Saga #1 (2026).cbz',comic(1,'Missing Saga'))
# Manual ZIP upload was removed. Exercise the local importer directly,
# while ensuring the removed public endpoint is inaccessible.
try:req('/api/bundles/import',b'{}');raise AssertionError('Removed ZIP endpoint allowed')
except urllib.error.HTTPError as e:assert e.code==404,e.code
def run_import():
 raw.seek(0)
 with zipfile.ZipFile(raw) as z:return bundle_import.import_zip(z,server.downloads.OUT,server.db,server.embedded_metadata,server.file_into_series,lambda p:server.render(p,0,True))
r=run_import();assert r['counts']=={'duplicate':1,'imported':1,'unmatched':1},r
assert len(list(folder.glob('*.cbz')))==2
r=run_import();assert r['counts']=={'duplicate':2,'unmatched':1},r
bad=io.BytesIO()
with zipfile.ZipFile(bad,'w') as z:z.writestr('../escape.cbz',comic(3))
try:
 with zipfile.ZipFile(bad) as z:bundle_import.validate_members(z)
 raise AssertionError('unsafe path allowed')
except ValueError:pass
assert len(list(folder.glob('*.cbz')))==2
print('PASS: both feeds merge; collections excluded, only verified bundles visible; removed upload endpoint, local exact import, duplicates, unmatched members and path traversal rejected.')
