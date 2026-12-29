import json,time,sqlite3
from unittest.mock import patch
import server,source_releases,downloads
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
for p in ('Western','Western Publishing'):(server.ROOT/p).mkdir()
def volume(ident,title,pub='Western',year=1964):
 return {'id':'gcd:'+str(ident),'gcd_id':ident,'title':title,'publisher':pub,'start_year':year,'release':'','cover':'','count':2,'volume':None}
v=volume(25001,'Fixture Alpha')
assert server.register_new_series(v['id'],verified=v,followed=False)['publisher']=='Western'
assert (server.ROOT/'Western'/'Fixture Alpha (1964)').is_dir()
assert (server.ROOT/'Western Publishing').is_dir()
v=volume(25002,'Fixture Beta','Western Publishing')
assert server.register_new_series(v['id'],verified=v,followed=False)['publisher']=='Western Publishing'
v=volume(25003,'Fixture Beta','Western')
assert server.register_new_series(v['id'],verified=v,followed=False)['publisher']=='Western Publishing'
with sqlite3.connect(server.DB) as c:
 c.execute("INSERT OR IGNORE INTO series_stats (publisher,series,file_count,year,cover_id,signature,start_year) VALUES ('Western','Fixture Beta (1964)',1,1964,'','fixture',1964)")
try:server.register_new_series('gcd:25004',verified=volume(25004,'Fixture Beta'),followed=False)
except ValueError as e:assert 'Multiple existing' in str(e)
else:raise AssertionError('ambiguous existing series accepted')
item={'kind':'bundle','title':'Fixture Pack #1 – 2 (1964)','publisher':'Western','year':1964,'page':'https://getcomics.org/other-comics/fixture-pack/'}
plan={'spec':{'numbers':['1','2'],'issue_years':{'1':'1964','2':'1964'}},'missing':2}
with patch.object(server,'bundle_download_plan',return_value=plan),patch.object(source_releases,'verify_extra',return_value={'state':'matched','direct':'https://getcomics.org/dls/fixture'}),patch.object(server,'materialize_bundle_plan',side_effect=ValueError('Publisher folder is ambiguous')),patch.object(downloads,'enqueue') as enqueue:
 r,status=server.queue_extra_release(item);assert status==200 and r['status']=='ambiguous' and r['error']=='Publisher folder is ambiguous' and r['id']
 r2,status=server.queue_extra_release(item);assert r2['id']==r['id'] and not enqueue.called
 assert not downloads.bundle_is_blocked(item['page'])
with patch.object(server,'bundle_download_plan',return_value=plan),patch.object(source_releases,'verify_extra') as verify,patch.object(downloads,'queue_usage',return_value={'used':20,'capacity':20}):
 r,status=server.queue_extra_release(item);assert 'queue is full' in r['message'] and not verify.called and not r.get('id')
print('PASS: exact catalog publisher folder, unique existing alias series, genuinely ambiguous duplicate rejection; visible deduplicated pre-transfer history, no blocklisting or transfer, queue-full no provider call.')

v=volume(27003,'Fixture Slash','AAM/Markosia',2007)
f=server.register_new_series(v['id'],verified=v,followed=False);assert f['publisher']=='Markosia Publishing' and (server.ROOT/'Markosia Publishing').is_dir()
assert server.comicvine.publisher('AAM/Markosia')==server.comicvine.publisher(f['publisher'])
print('PASS: verified catalog slash publisher maps to a safe exact canonical folder.')
