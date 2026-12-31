import sqlite3,json,time
from unittest.mock import patch
import server,source_releases,comicvine,gcd_local
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
with sqlite3.connect(gcd_local.INDEX) as c:
 c.executescript("CREATE TABLE series(id INTEGER,name TEXT,publisher TEXT,publisher_key TEXT,normalized TEXT,year INTEGER,year_uncertain INTEGER,current INTEGER,issue_count INTEGER);CREATE TABLE issue(id INTEGER,series_id INTEGER,number TEXT,key_date TEXT,on_sale_date TEXT,on_sale_uncertain INTEGER,title TEXT);")
 c.executemany("INSERT INTO series VALUES(?,?,?,?,?,?,?,?,?)",[(1,'Fixture Hero','DC','dccomics','fixturehero',2005,0,0,2),(2,'Fixture Hero','DC','dccomics','fixturehero',2020,0,0,1),(3,'Fixture Hero','Marvel','marvel','fixturehero',2005,0,0,1)])
 for id,series,n,year in [(1,1,'1',2005),(2,1,'2',2005),(3,2,'1',2020),(4,3,'1',2005)]:
  c.execute('INSERT INTO issue VALUES(?,?,?,?,?,0,?)',(id,series,n,f'{year}-01-01',f'{year}-01-01',''))
def item(s,n,year,pub):
 return dict(title=s,number=str(n),year=year,page=f'https://getcomics.org/{pub}/{s.lower().replace(" ","-")}-{n}-{year}/',tags=[],listed=int(time.time()),kind='issue')
rows=[item('Fixture Hero',1,2005,'dc'),item('Fixture Hero',2,2005,'dc'),item('Fixture Hero',1,2020,'dc'),item('Fixture Hero',1,2005,'marvel'),item('Mystery',1,2020,'dc'),item('Mystery',2,2020,'dc')]
data={'updated':int(time.time()),'items':rows,'extras':[]}
source_releases.CACHE.write_text(json.dumps(data))
with patch.object(comicvine,'request',side_effect=AssertionError('Live Comic Vine call forbidden')):
 d=server.source_feed(data)['items']
 assert len(d)==6
 assert d[0]['series_group']==d[1]['series_group'],d[:2]
 assert d[0]['series_group']!=d[2]['series_group']!=d[3]['series_group']
 assert d[0]['series_count']['count']==2 and d[2]['series_count']['count']==1
 assert d[4]['series_group']!=d[5]['series_group']
 with patch.object(source_releases,'search',return_value={'items':rows,'next_page':None}):
  assert len(server.discover_search('fixture')['items'])==6
print('PASS: local GCD identifies exact volumes and counts, publisher/year variants separated, unknown series not guessed, exact search unchanged, no API calls.')
