import os,sqlite3,json,time,io,zipfile
from unittest.mock import patch
from PIL import Image
os.environ['COMICS_BUNDLE_BACKGROUND_CV']='0'
import server,source_releases,downloads,gcd_local,comicvine
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
with sqlite3.connect(gcd_local.INDEX) as c:
 c.executescript("CREATE TABLE series(id INTEGER,name TEXT,publisher TEXT,publisher_key TEXT,normalized TEXT,year INTEGER,year_uncertain INTEGER,current INTEGER,issue_count INTEGER);CREATE TABLE issue(id INTEGER,series_id INTEGER,number TEXT,key_date TEXT,on_sale_date TEXT,on_sale_uncertain INTEGER,title TEXT);")
 c.execute("INSERT INTO series VALUES(1,'Offline Detective','DC','dccomics','offlinedetective',2005,0,0,2)")
 for n in (1,2):c.execute("INSERT INTO issue VALUES(?,1,?,'2005-01-01','2005-01-01',0,'')",(n,str(n)))
 c.execute("INSERT INTO series VALUES(2,'Conflicting Detective','DC','dccomics','conflictingdetective',2005,0,0,1)")
 c.execute("INSERT INTO issue VALUES(3,2,'1','2005-01-01','2005-01-01',0,'')")
def fixture(name,numbers):
 return dict(title=f'{name} #{numbers} (2005)',kind='bundle',year=2005,number='',page='https://getcomics.org/dc/'+name.lower().replace(' ','-')+'/',tags=[],listed=int(time.time()),publisher='DC Comics')
known=fixture('Offline Detective','1 – 2');unknown=fixture('Obscure Offline','1 – 2');partial=fixture('Partial Offline','4 – 5');conflict=fixture('Conflicting Detective','1 – 2');dead=fixture('Dead Offline','1 – 2')
items=[known,unknown,partial,conflict,dead]
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'items':[],'extras':items}))
with source_releases.check_conn() as c:
 c.execute('CREATE TABLE IF NOT EXISTS bundle_links(page TEXT PRIMARY KEY,state TEXT NOT NULL,expires INTEGER NOT NULL)')
 c.executemany('INSERT OR REPLACE INTO bundle_links VALUES (?,?,?)',[(i['page'],'unavailable' if i is dead else 'matched',int(time.time())+3600) for i in items])
comicvine.KEY.write_text('fixture-only')
def forbid(*a,**k):raise AssertionError('Background attempted a live Comic Vine call')
with patch.object(comicvine,'request',side_effect=forbid),patch.object(comicvine,'series_gaps',side_effect=forbid),patch.object(server,'cv_available',side_effect=forbid):
 assert server.bundle_metadata_step() is False
 data=server.source_feed({'updated':int(time.time()),'items':[],'extras':items})
 assert {i['page'] for i in data['extras']}=={known['page'],unknown['page']},[(i['title'],i['bundle_metadata_state']) for i in data['extras']]
 assert not server.bundle_download_ready(server.bundle_download_plan(conflict))
 assert server.bundle_download_plan(unknown)['spec']['source_only']
 with patch.object(source_releases,'search',return_value={'items':items,'next_page':None}):
  s=server.discover_search('offline')
 assert s['pending_bundles']==0 and {i['page'] for i in s['lookup_bundles']}=={partial['page'],conflict['page']},s
 plan=server.bundle_download_plan(known)
 run=server.materialize_bundle_plan(plan)
 def comic(n):
  b=io.BytesIO();im=io.BytesIO();Image.new('RGB',(60,90),'orange').save(im,'PNG')
  with zipfile.ZipFile(b,'w') as z:
   z.writestr('001.png',im.getvalue())
   z.writestr('ComicInfo.xml',f'<ComicInfo><Series>Offline Detective</Series><Number>{n}</Number><Year>2005</Year><Publisher>DC Comics</Publisher></ComicInfo>')
  return b.getvalue()
 archive=downloads.OUT/'fixture.zip'
 with zipfile.ZipFile(archive,'w') as z:
  for n in (1,2):z.writestr(f'Offline Detective {n} (2005).cbz',comic(n))
 result=server.file_download_result(archive,{'kind':'bundle','publisher':'DC Comics','series':known['title'],'number':'bundle','year':'2005','release_page':known['page'],'bundle_run':run})
 assert result['filed'] and result['bundle_result']['counts']=={'imported':2},result
 assert server.bundle_download_plan(known)['missing']==0
 try:server.manual_bundle_metadata(dead['page']);raise AssertionError('Unavailable link accepted')
 except ValueError:pass
# Explicit selected partial pack only: emulate provider response, count the requests.
calls=[]
vol={'id':101,'name':'Partial Offline','publisher':{'name':'DC Comics'},'start_year':'2005','count_of_issues':5}
def cvrequest(endpoint,params,publisher_name=None):
 calls.append((endpoint,params.get('query')))
 assert endpoint=='search' and params['query']=='Partial Offline',params
 return {'results':[vol]}
def gaps(rows,volume=None,**kwargs):
 calls.append(('issues',volume['id']))
 assert volume['id']==101
 comicvine.cache_put('series-issues','101',[{'id':100+n,'issue_number':str(n),'volume':{'id':101},'cover_date':'2005-05-01'} for n in (4,5)],3600)
 return {'state':'matched'}
with patch.object(server,'cv_available',return_value=True),patch.object(comicvine,'request',side_effect=cvrequest),patch.object(comicvine,'series_gaps',side_effect=gaps):
 result=server.manual_bundle_metadata(partial['page'])
 assert result.get('item',{}).get('bundle_ready'),result
 assert calls==[('search','Partial Offline'),('issues',101)],calls
 assert server.bundle_metadata_step() is False and len(calls)==2
print('PASS: zero live calls for background/feed/search/filing, known and strict source bundles actionable, conflicting/partial/dead hidden, ownership tracked; only selected manual bundle uses metadata API.')


# Replenish based on actual actionable supply, not total count. No source
# HTTP request during a provider pause or while enough packs are visible.
from urllib.request import Request
now=int(time.time())
class Response:
 url=source_releases.EXTRA_FEED
 headers={'Content-Type':'application/rss+xml'}
 def __enter__(self):return self
 def __exit__(self,*a):pass
 def read(self,*a):return b'<rss><channel></channel></rss>'
seen=[]
def open_feed(req,timeout=12):
 seen.append(req.full_url);return Response()
with patch.object(server.getcomics.OPENER,'open',side_effect=open_feed),patch.object(server.getcomics,'pause_until',return_value=0):
 source_releases.RECENT_BUNDLE_SCAN.write_text(json.dumps({'page':1,'version':5,'goal':500,'next_at':now+7200,'policy':'missing-v1','reason':'supply'}))
 source_releases.recent_bundle_step(available=50);assert not seen
 source_releases.recent_bundle_step(available=0);assert not seen,'shrinking supply must not bypass cooldown'
 source_releases.RECENT_BUNDLE_SCAN.write_text(json.dumps({'page':1,'version':5,'goal':500,'next_at':0,'policy':'missing-v1','reason':'supply'}))
 source_releases.recent_bundle_step(available=0);assert len(seen)==1,seen
 source_releases.recent_bundle_step(available=0);assert len(seen)==1,'end of feed cooldown ignored'
with patch.object(server.getcomics.OPENER,'open',side_effect=forbid),patch.object(server.getcomics,'pause_until',return_value=now+400):
 source_releases.RECENT_BUNDLE_SCAN.write_text(json.dumps({'page':1,'version':5,'goal':500,'next_at':0}))
 source_releases.recent_bundle_step(available=0)
print('PASS: offline replenishment resumes when cooldown expires, respects provider pause and bounded feed cooldown.')
