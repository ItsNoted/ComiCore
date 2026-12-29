import io,json,time,sqlite3,zipfile,threading,urllib.request,http.cookiejar
from PIL import Image
import server,source_releases,comicvine,new_series
pub='Ablaze';series='Fixture Cimmerian (2026)';title='Fixture Cimmerian';folder=server.ROOT/pub/series;folder.mkdir(parents=True)
for n in (1,2):
 with zipfile.ZipFile(folder/f'Fixture Cimmerian Issue {n:03} (2026).cbz','w') as z:
  im=io.BytesIO();Image.new('RGB',(120,180),'orange').save(im,'JPEG');z.writestr('page1.jpg',im.getvalue())
server.init_coverage();server.make_index();comicvine.KEY.write_text('synthetic-only-key')
v={'id':12345,'name':title,'publisher':{'name':pub},'start_year':'2026','count_of_issues':2}
new_series.add(v['id'],pub,series,{'id':v['id'],'title':title,'publisher':pub,'start_year':2026,'volume':v,'count':2,'release':'','cover':''})
comicvine.cache_put('series-issues',str(v['id']),[{'id':i,'issue_number':str(i),'volume':{'id':v['id']},'cover_date':'2026-12-01','store_date':'2026-12-01','name':''} for i in (1,2)],86400)
page='https://getcomics.org/other-comics/fixture-cimmerian-3-2026/'
items=[{'title':title,'number':str(i),'year':2026,'listed':int(time.time()),'page':f'https://getcomics.org/other-comics/fixture-cimmerian-{i}-2026/','tags':['Other Comics','Ablaze'],'kind':'issue'} for i in (3,4)]
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'items':items}));source_releases.register(page,pub,series)
# Simulate the exact bug: catalog cache exists but no persisted summary row.
with sqlite3.connect(server.COVERAGE_DB) as c:assert not c.execute('select 1 from coverage where publisher=? and series=?',(pub,series)).fetchone()
r=server.series_overview(pub,series);assert r['metadata']['catalog_total']==3 and r['local_numbered']==2 and [x['number'] for x in r['issues'] if not x['files']]==['3'],r
with sqlite3.connect(server.COVERAGE_DB) as c:assert c.execute('select state,missing,owned,catalog from coverage where publisher=? and series=?',(pub,series)).fetchone()==('missing',1,2,3)
listener=server.ThreadingHTTPServer(('127.0.0.1',18872),server.Handler);threading.Thread(target=listener.serve_forever,daemon=True).start();base='http://127.0.0.1:18872';op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def req(path,d=None):return json.load(op.open(urllib.request.Request(base+path,data=None if d is None else json.dumps(d).encode(),headers={'Origin':base,'Content-Type':'application/json'}),timeout=10))
req('/api/setup/password',{'password':'fixture-only-password'});req('/api/setup/finish',{})
x=req('/api/series?coverage=missing&page=1&limit=36');assert x['items'][0]['coverage']=='missing' and x['items'][0]['missing']==1,x
print('PASS: cached tracked volume writes Home badge, registered source #3 supplements two CV items, unregistered #4 is not invented, Home missing filter returns correct result.')

(server.DATA/'publisher-series-catalog.json').write_text(json.dumps([{'publisher':pub,'title':title,'start_year':2026,'complete_issue_count':3,'source':'https://lunardistribution.com/home/catalogorder/fixture'}]))
with zipfile.ZipFile(folder/'Fixture Cimmerian Issue 003 (2026).cbz','w') as z:
 im=io.BytesIO();Image.new('RGB',(120,180),'orange').save(im,'JPEG');z.writestr('page1.jpg',im.getvalue())
server.make_index();r=server.series_overview(pub,series);assert r['metadata']['catalog_total']==3 and r['metadata']['unknown_catalog']==0 and r['local_numbered']==3,r
with sqlite3.connect(server.COVERAGE_DB) as c:assert c.execute('select state,missing,owned,catalog from coverage where publisher=? and series=?',(pub,series)).fetchone()==('complete',0,3,3)
x=req('/api/series?coverage=complete&page=1&limit=36');assert x['items'][0]['coverage']=='complete',x
print('PASS: exact distributor-verified run with all three files becomes Up to date; incomplete catalog still not falsely complete.')
