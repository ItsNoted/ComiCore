import io,sqlite3,json,zipfile,time,tempfile,pathlib
from PIL import Image
import server,source_releases,downloads,gcd_local,bundle_import
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
with sqlite3.connect(gcd_local.INDEX) as c:
 c.executescript("CREATE TABLE series(id INTEGER,name TEXT,publisher TEXT,publisher_key TEXT,normalized TEXT,year INTEGER,year_uncertain INTEGER,current INTEGER,issue_count INTEGER);CREATE TABLE issue(id INTEGER,series_id INTEGER,number TEXT,key_date TEXT,on_sale_date TEXT,on_sale_uncertain INTEGER,title TEXT);")
 c.execute("INSERT INTO series VALUES(11,'Fixture Detective','DC','dccomics','fixturedetective',2005,0,0,3)")
 for n in range(1,4):c.execute("INSERT INTO issue VALUES(?,11,?,'2005-01-01','2005-01-01',0,'')",(n,str(n)))
item={'title':'Fixture Detective #1 – 3 (2005)','kind':'bundle','year':2005,'number':'','page':'https://getcomics.org/dc/fixture-detective-1-3-2005/','tags':[],'listed':int(time.time()),'publisher':'DC Comics'}
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'items':[],'extras':[item]}))
plan=server.bundle_plan(item);assert plan and plan['missing']==3 and plan['owned']==0 and plan['folder'] is None,plan
folder=server.register_new_series(plan['value']['id'],verified=plan['value'])
preferred={**plan['spec'],'publisher':folder['publisher'],'series':folder['series']}
def comic(n):
 b=io.BytesIO();img=io.BytesIO();Image.new('RGB',(80,120),'orange').save(img,'JPEG')
 with zipfile.ZipFile(b,'w') as z:
  z.writestr('page.jpg',img.getvalue())
  z.writestr('ComicInfo.xml',f'<ComicInfo><Series>Fixture Detective</Series><Number>{n}</Number><Year>2005</Year><Publisher>DC Comics</Publisher></ComicInfo>')
 return b.getvalue()
def run():
 b=io.BytesIO()
 with zipfile.ZipFile(b,'w') as z:
  for n in range(1,4):z.writestr(f'Fixture Detective {n:02} (2005) (Digital).cbz',comic(n))
 b.seek(0)
 with zipfile.ZipFile(b) as z:return bundle_import.import_zip(z,downloads.OUT,server.db,server.embedded_metadata,server.file_into_series,lambda p:server.render(p,0,True),preferred=preferred)
r=run();assert r['counts']=={'imported':3},r
plan=server.bundle_plan(item);assert plan['missing']==0 and plan['owned']==3,plan
r=run();assert r['counts']=={'duplicate':3},r
assert not bundle_import.target_for({'series':'Other','issue_number':'1','year':2005},'Other #1 (2005).cbz',[],preferred)
assert not bundle_import.target_for({'series':'Fixture Detective','issue_number':'4','year':2005},'Fixture Detective #4 (2005).cbz',[],preferred)
print('PASS: fresh metadata-backed series, all three files imported, preflight 3/3 owned, duplicate members rejected, wrong series and range rejected.')

# Catalog title and advertised title may differ; only the two verified titles are accepted.
alias={'title':'Fixture and the Detective','canonical_title':'Fixture: The Detective','series':'Fixture - The Detective (2005)','publisher':'DC Comics','numbers':['1','2'],'year':2005,'end_year':2006,'issue_year_options':{'1':['2005'],'2':['2005','2006']}}
assert bundle_import.target_for({'series':'Fixture: The Detective','issue_number':'2','year':'2006'},'Fixture - The Detective 002 (2006).cbz',[],alias)
assert bundle_import.target_for({},'Fixture and the Detective 001 (2005).cbz',[],alias)
assert not bundle_import.target_for({},'Fixture and the Detective 001 (2006).cbz',[],alias)
assert not bundle_import.target_for({},'Fixture The Detective Returns 001 (2005).cbz',[],alias)
# Recognize a real ZIP comic with an incorrect extension and retain its exact content.
import hashlib
raw=comic(1)
b=io.BytesIO()
with zipfile.ZipFile(b,'w') as z:z.writestr('Fixture Detective 01 (2005).cbr',raw)
b.seek(0)
seen=[]
with zipfile.ZipFile(b) as z:
 result=bundle_import.import_zip(z,downloads.OUT,server.db,server.embedded_metadata,lambda p,t:seen.append((p.suffix,hashlib.sha256(p.read_bytes()).hexdigest())),lambda p:server.render(p,0,True),preferred=preferred)
assert result['counts']=={'imported':1} and seen==[('.cbz',hashlib.sha256(raw).hexdigest())],(result,seen)
print('PASS: canonical-title variants, incorrect issue year and unrelated title rejection, mislabeled archive format preserved.')

# Test the application's automatic recovery path, not the manual retry CLI.
staged=downloads.OUT/'Fixture Detective #1 – 3 (2005).zip'
with zipfile.ZipFile(staged,'w') as z:
 for n in range(1,4):z.writestr(f'Fixture Detective {n:02} (2005).cbz',comic(n))
jobid='fixture-held'
downloads.JOBS[jobid]={'id':jobid,'created':time.time(),'filename':staged.name,'status':'complete','filed':False,'target':{'kind':'bundle','publisher':'DC Comics','series':item['title'],'number':'bundle','year':'2005','release_page':item['page']}}
assert server.held_bundle_step()
j=downloads.JOBS[jobid]
assert j['filed'] and j['bundle_result']['counts']=={'duplicate':3} and not staged.exists(),j
assert not server.held_bundle_step()
# Exercise normal first-time bundle filing with a new, non-hardcoded subtitle
# and a January cover whose actual transfer year is the preceding December.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(12,'Fixture New Title','DC','dccomics','fixturenewtitle',2004,0,0,2)")
 c.execute("INSERT INTO issue VALUES(21,12,'1','2004-12-00','2004-11-01',0,'')")
 c.execute("INSERT INTO issue VALUES(22,12,'2','2005-01-00','',1,'')")
sub={'title':'Fixture New Title – A Different Subtitle #1 – 2 (2004-2005)','kind':'bundle','year':2004,'number':'','page':'https://getcomics.org/other-comics/fixture-new-title-1-2-2004/','tags':[],'listed':int(time.time()),'publisher':''}
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(sub);source_releases.CACHE.write_text(json.dumps(raw))
plan=server.bundle_plan(sub)
assert plan and plan['value']['gcd_id']==12 and plan['spec']['issue_year_options']['2']==['2004','2005'],plan
assert server.bundle_plan({**sub,'title':'Fixture New Title – A Different Subtitle #1 – 3 (2004-2005)'}) is None
assert server.bundle_plan({**sub,'title':'Fixture New Title – A Different Subtitle #2 – 3 (2004-2005)'}) is None
assert server.bundle_plan({**sub,'publisher':'Marvel'}) is None
subfile=downloads.OUT/(sub['title']+'.zip')
def subcomic(n):
 b=io.BytesIO();img=io.BytesIO();Image.new('RGB',(80,120),'orange').save(img,'JPEG')
 with zipfile.ZipFile(b,'w') as z:z.writestr('page.jpg',img.getvalue())
 return b.getvalue()
with zipfile.ZipFile(subfile,'w') as z:
 for n in (1,2):z.writestr(f'Fixture New Title {n:02} (2004).cbr',subcomic(n))
result=server.file_download_result(subfile,{'kind':'bundle','publisher':'','series':sub['title'],'number':'bundle','year':'2004','release_page':sub['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':2},result
assert server.bundle_plan(sub)['missing']==0
# The retry timer is durable and actual next_at comes from the queue row.
now=int(time.time())
first_key=(folder['publisher'],folder['series'])
with sqlite3.connect(server.COVERAGE_DB) as c:c.execute('INSERT OR REPLACE INTO page_lookup_queue VALUES (?,?,?,?,1)',(*first_key,now-180,now+240))
requested,next_at=server.enqueue_page_lookup(*first_key)
assert requested==now-180 and next_at==now+240,(requested,next_at)
print('PASS: background retry with no transfer, no duplicate/repeated filing, generic subtitle and date matching through actual filing handler, durable queued refresh timing.')

# The new series is automatically queued, before navigating to its page.
newfolder=server.bundle_plan(sub)['folder'];newkey=(newfolder['publisher'],newfolder['series'])
with sqlite3.connect(server.COVERAGE_DB) as c:
 assert c.execute('SELECT priority FROM page_lookup_queue WHERE publisher=? AND series=?',newkey).fetchone()==(2,)
# A complete GCD-backed series must not become a blocked spinner just
# because Comic Vine is waiting. A real overview call uses local data.
server.comicvine.KEY.write_text('fixture-only')
overview=server.series_overview(*newkey)
m=overview['metadata']
assert m['state']=='matched' and m['owned']==2 and not m.get('metadata_refreshing') and not m.get('metadata_deferred'),m
# Reconcile an unresolved metadata queue with an existing deferred schedule.
original=server.series_gap_result
server.series_gap_result=lambda *a,**k:{'state':'temporary'}
overview=server.series_overview(*first_key)
assert overview['metadata']['metadata_deferred'] and overview['metadata']['metadata_retry_at']==next_at,overview['metadata']
server.series_gap_result=original
print('PASS: automatic metadata enqueue before opening series, full catalog never stuck refreshing, deferred queue stays scheduled.')

# Publisherless independent pack spans publishers and a mislabeled issue.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(91,'Fixture Continuation','Indie Press','indiepress','fixturecontinuation',1984,0,0,3)")
 c.execute("INSERT INTO series VALUES(92,'Fixture Continuation','Second Press','secondpress','fixturecontinuation',1987,0,0,2)")
 for iid,vid,n,date in [(901,91,'1','1984-01-00'),(902,91,'3 (2)','1985-01-00'),(903,91,'3','1986-01-00'),(904,92,'4','1987-01-00'),(905,92,'5','1987-03-00')]:
  c.execute("INSERT INTO issue VALUES(?,?,?,?,?,0,'')",(iid,vid,n,date,''))
cross={'title':'Fixture Continuation #1 – 5 (1984)','kind':'bundle','year':1984,'number':'','page':'https://getcomics.org/other-comics/fixture-continuation-1-5/','tags':[],'listed':int(time.time()),'publisher':''}
plan=server.bundle_plan(cross)
assert plan and plan['spec']['issue_years']=={'1':'1984','2':'1985','3':'1986','4':'1987','5':'1987'} and len(plan['segments'])==2,plan
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(cross);source_releases.CACHE.write_text(json.dumps(raw))
staged=downloads.OUT/(cross['title']+'.zip')
with zipfile.ZipFile(staged,'w') as z:
 for n in range(1,6):z.writestr(f'Fixture Continuation {n}.cbz',subcomic(n))
result=server.file_download_result(staged,{'kind':'bundle','publisher':'','series':cross['title'],'number':'bundle','year':'1984','release_page':cross['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':5},result
with server.db() as c:
 assert c.execute("SELECT count(*) FROM comics WHERE publisher='Indie Press'").fetchone()[0]==3
 assert c.execute("SELECT count(*) FROM comics WHERE publisher='Second Press'").fetchone()[0]==2
assert server.bundle_plan(cross)['owned']==5
# Missing dates are safe only with explicit in-range years in a unique full run.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(93,'Fixture Sparse','Indie Press','indiepress','fixturesparse',2022,0,0,2)")
 c.execute("INSERT INTO issue VALUES(906,93,'1','2022-12-00','',1,'')")
 c.execute("INSERT INTO issue VALUES(907,93,'2','','',1,'')")
sparse={'title':'Fixture Sparse #1 – 2 (2022-2024)','kind':'bundle','publisher':''}
plan=server.bundle_plan(sparse);assert plan and plan['spec']['issue_year_options']['2']==[],plan
run={**plan['spec'],'publisher':'Indie Press','series':'Fixture Sparse (2022)'}
assert bundle_import.target_for({},'Fixture Sparse 02 (of 02) (2024).cbz',[],run)
assert not bundle_import.target_for({},'Fixture Sparse 02 (of 03) (2024).cbz',[],run)
assert not bundle_import.target_for({},'Fixture Sparse 02 (of 02) (2025).cbz',[],run)
# Identical publisherless catalog runs are genuinely ambiguous: never guess.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(94,'Fixture Sparse','Other Press','otherpress','fixturesparse',2022,0,0,2)")
 c.execute("INSERT INTO issue VALUES(908,94,'1','2022-12-00','',1,'')")
 c.execute("INSERT INTO issue VALUES(909,94,'2','','',1,'')")
assert server.bundle_plan(sparse) is None
print('PASS: publisherless exact full run, cross-publisher continuation, misprinted issue number, number-only archive names, sparse dates, ambiguous publisher rejection.')

# A full issue title embedded as a series field is not a different series
# when the exact title, number, year and publisher identify a catalog issue.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(95,'Fixture Single','Indie Press','indiepress','fixturesingle',2024,0,1,1)")
 c.execute("INSERT INTO issue VALUES(910,95,'19','2026-08-12','2026-08-12',0,'')")
v={'id':'gcd:95','gcd_id':95,'title':'Fixture Single','publisher':'Indie Press','start_year':2024,'release':'','cover':'','count':1,'volume':None}
f=server.register_new_series(v['id'],verified=v)
t={'publisher':f['publisher'],'series':f['series'],'number':'19','year':'2026'}
meta={'series':'Fixture Single #19 – Story Title','year':'2026','publisher':'Indie Press'}
assert server.issue_labeled_series_match(meta,t)
for wrong in ({**meta,'series':'Fixture Single #18 – Story Title'},{**meta,'series':'Fixture Single Quarterly #19 – Story Title'},{**meta,'publisher':'Other Press'},{**meta,'year':'2025'},{**meta,'issue_number':'20'}):assert not server.issue_labeled_series_match(wrong,t),wrong
path=downloads.OUT/'Fixture Single Issue 019 (2026).cbz'
img=io.BytesIO();Image.new('RGB',(80,120),'orange').save(img,'JPEG')
with zipfile.ZipFile(path,'w') as z:
 z.writestr('page.jpg',img.getvalue())
 z.writestr('ComicInfo.xml','<ComicInfo><Series>Fixture Single #19 – Story Title</Series><Year>2026</Year><Publisher>Indie Press</Publisher></ComicInfo>')
jobid='fixture-held-single'
downloads.JOBS[jobid]={'id':jobid,'created':time.time(),'filename':path.name,'status':'complete','filed':False,'error':'Downloaded; filing held: Embedded series does not match','target':t}
assert server.held_single_step()
assert downloads.JOBS[jobid]['filed'] and not path.exists()
assert not server.held_single_step()
print('PASS: issue-title metadata automatically recovers existing single-issue file; wrong issue, publisher, year and similarly named series rejected.')

# Same-name unnumbered collected edition must not hide a uniquely
# expanded canonical title. Cover-only variant is never filed as issue #1.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(96,'Fixture Traveller: New Lands','Indie Press','indiepress','fixturetravellernewlands',2011,0,0,1)")
 c.execute("INSERT INTO issue VALUES(911,96,'[nn]','2011-01-00','',1,'')")
 c.execute("INSERT INTO series VALUES(97,'Fixture Traveller of Space: New Lands','Indie Press','indiepress','fixturetravellerofspacenewlands',2011,0,0,2)")
 c.execute("INSERT INTO issue VALUES(912,97,'1','2011-10-00','2011-08-01',0,'')")
 c.execute("INSERT INTO issue VALUES(913,97,'2','2012-01-00','2011-12-01',0,'')")
pack={'title':'Fixture Traveller – New Lands #1 – 2 (2011-2012)','kind':'bundle','year':2011,'number':'','page':'https://getcomics.org/other-comics/fixture-traveller-new-lands-1-2/','tags':[],'listed':int(time.time()),'publisher':'Indie Press'}
plan=server.bundle_plan(pack)
assert plan and plan['value']['gcd_id']==97,plan
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(pack);source_releases.CACHE.write_text(json.dumps(raw))
stage=downloads.OUT/(pack['title']+'.zip')
full=subcomic(1)
with zipfile.ZipFile(stage,'w') as z:
 z.writestr('Fixture Traveller - New Lands 01 (2011) (Variant ONLY).cbz',b'cover only fixture')
 z.writestr('Fixture Traveller - New Lands 01 (of 02) (2011).cbz',full)
 z.writestr('Fixture Traveller - New Lands 02 (of 02) (2012).cbz',subcomic(2))
result=server.file_download_result(stage,{'kind':'bundle','publisher':'Indie Press','series':pack['title'],'number':'bundle','year':'2011','release_page':pack['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':2,'ignored':1},result
assert server.bundle_plan(pack)['owned']==2
folder=server.bundle_plan(pack)['folder']
file=next((server.ROOT/folder['publisher']/folder['series']).glob('*001*'))
assert file.read_bytes()==full
print('PASS: unnumbered collection rejected, exact expanded title resolved, complete issue wins over explicit cover-only extra.')

# The highest resolution complete copy must win even when the low quality
# scan appears first and a high resolution fragment appears last.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(98,'Fixture Quality','Indie Press','indiepress','fixturequality',2022,0,0,2)")
 c.execute("INSERT INTO issue VALUES(914,98,'1','2022-01-01','2022-01-01',0,'')")
 c.execute("INSERT INTO issue VALUES(915,98,'2','2022-02-01','2022-02-01',0,'')")
qpack={'title':'Fixture Quality #1 – 2 (2022)','kind':'bundle','year':2022,'number':'','page':'https://getcomics.org/other-comics/fixture-quality-1-2/','tags':[],'listed':int(time.time()),'publisher':''}
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(qpack);source_releases.CACHE.write_text(json.dumps(raw))
def scan(pages,width):
 out=io.BytesIO();im=io.BytesIO();Image.new('RGB',(width,int(width*1.5)),'orange').save(im,'JPEG')
 with zipfile.ZipFile(out,'w') as z:
  for n in range(pages):z.writestr(f'{n:03}.jpg',im.getvalue())
 return out.getvalue()
low=scan(10,100);high=scan(10,200);fragment=scan(3,400)
stage=downloads.OUT/(qpack['title']+'.zip')
with zipfile.ZipFile(stage,'w') as z:
 z.writestr('Fixture Quality 01 (2022) (scan low).cbz',low)
 z.writestr('Fixture Quality 01 (2022) (digital).cbz',high)
 z.writestr('Fixture Quality 01 (2022) (fragment).cbz',fragment)
 z.writestr('Fixture Quality 02 (2022).cbz',low)
result=server.file_download_result(stage,{'kind':'bundle','publisher':'','series':qpack['title'],'number':'bundle','year':'2022','release_page':qpack['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':2,'duplicate':2},result
folder=server.bundle_plan(qpack)['folder']
winner=next((server.ROOT/folder['publisher']/folder['series']).glob('*001*'))
assert winner.read_bytes()==high,result
# A later better-quality copy must never overwrite an existing owned file.
stage=downloads.OUT/(qpack['title']+'.zip')
with zipfile.ZipFile(stage,'w') as z:
 z.writestr('Fixture Quality 01 (2022).cbz',scan(10,300))
result=server.file_download_result(stage,{'kind':'bundle','publisher':'Indie Press','series':qpack['title'],'number':'bundle','year':'2022','release_page':qpack['page']})
assert result['filed'] and result['bundle_result']['counts']=={'duplicate':1} and winner.read_bytes()==high,result
print('PASS: higher-resolution complete copy selected, high-resolution fragment skipped, existing owned file never overwritten.')

# Undated filenames with scanner/edition suffixes resolve via catalog dates.
# A redundant exact TPB must wait until the entire single-issue run is owned.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(99,'Fixture Undated','Indie Press','indiepress','fixtureundated',2011,0,0,2)")
 c.execute("INSERT INTO issue VALUES(916,99,'1','2011-12-00','2011-10-01',0,'')")
 c.execute("INSERT INTO issue VALUES(917,99,'2','2012-02-00','2011-12-01',0,'')")
pack={'title':'Fixture Undated #1 – 2 (2011-2012)','kind':'bundle','year':2011,'number':'','page':'https://getcomics.org/other-comics/fixture-undated-1-2/','tags':[],'listed':int(time.time()),'publisher':''}
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(pack);source_releases.CACHE.write_text(json.dumps(raw))
plan=server.bundle_plan(pack);assert plan
run={**plan['spec'],'publisher':'Indie Press','series':'Fixture Undated (2011)'}
assert bundle_import.target_for({},'Fixture Undated 02 (iPad Rip) (Scanner).cbz',[],run)['year']=='2011'
assert not bundle_import.target_for({},'Fixture Undated 03 (iPad Rip).cbz',[],run)
assert not bundle_import.target_for({},'Other Undated 02 (iPad Rip).cbz',[],run)
assert not bundle_import.redundant_collection_candidate('Other Title (2012)(TPB).cbz',run)
stage=downloads.OUT/(pack['title']+'.zip')
with zipfile.ZipFile(stage,'w') as z:
 z.writestr('Fixture Undated 01 (2011).cbz',subcomic(1))
 z.writestr('Fixture Undated (2012)(TPB)(Scanner).cbz',b'collection fixture')
t={'kind':'bundle','publisher':'','series':pack['title'],'number':'bundle','year':'2011','release_page':pack['page']}
result=server.file_download_result(stage,t)
assert not result['filed'] and result['bundle_result']['counts']=={'imported':1,'unmatched':1} and stage.exists(),result
# Recover after the missing individual issue arrives; do not discard a TPB prematurely.
with zipfile.ZipFile(stage,'a') as z:z.writestr('Fixture Undated 02 (iPad Rip) (Scanner).cbz',subcomic(2))
result=server.file_download_result(stage,result['target'])
assert result['filed'] and result['bundle_result']['counts']=={'duplicate':1,'imported':1,'ignored':1},result
assert server.bundle_plan(pack)['owned']==2 and not stage.exists()
print('PASS: undated edition suffix resolved; redundant TPB retained until all singles present, then automatically ignored.')

# GCD's partial metadata is supplemented from an exact cached CV volume;
# title articles can vary and a late-year scan's label may be one year ahead.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(100,'The Fixture Scholar: The Lost Date','Indie Press','indiepress','thefixturescholarthelostdate',2008,0,0,3)")
 c.execute("INSERT INTO issue VALUES(1001,100,'1','2008-12-00','2008-10-01',0,'')")
 c.execute("INSERT INTO issue VALUES(1002,100,'2','','',1,'')")
 c.execute("INSERT INTO issue VALUES(1003,100,'3','2009-03-00','2009-01-01',0,'')")
cv=server.comicvine
v={'id':10001,'name':'The Fixture Scholar: The Lost Date','publisher':{'name':'Indie Press'},'start_year':'2008','count_of_issues':3}
cv.cache_put('volume-search',cv.norm(v['name']),[v],3600)
cv.cache_put('series-issues','10001',[{'id':100002,'issue_number':'2','volume':{'id':10001},'cover_date':'2009-02-01','store_date':None}],3600)
# Both leading and subtitle articles omitted can be resolved by applying
# exact article variants independently, not general fuzzy matching.
pack={'title':'The Fixture Scholar – Lost Date #1 – 3 (2008-2009)','kind':'bundle','publisher':'Indie Press'}
plan=server.bundle_plan(pack);assert plan and plan['spec']['issue_years']['2']=='2009',plan
run={**plan['spec'],'publisher':'Indie Press','series':'The Fixture Scholar - The Lost Date (2008)'}
assert bundle_import.target_for({},'The Fixture Scholar - Lost Date 02 (Scanner).cbz',[],run)['year']=='2009'
assert bundle_import.target_for({},'The Fixture Scholar - Lost Date 01 (2009).cbz',[],run)['year']=='2008'
assert not bundle_import.target_for({},'The Fixture Scholar - Lost Date 01 (2010).cbz',[],run)
print('PASS: exact article variant, cached Comic Vine date supplementation and verified close-of-year scanner label.')

# A series absent from GCD can still be filed via an exact, complete,
# unambiguous cached Comic Vine volume; missing metadata prevents queueing.
v={'id':10002,'name':'Fixture CV Only','publisher':{'name':'Indie Press'},'start_year':'2023','count_of_issues':2}
cv.cache_put('volume-search',cv.norm(v['name']),[v],3600)
cv.cache_put('series-issues','10002',[{'id':100003,'issue_number':'1','volume':{'id':10002},'cover_date':'2023-08-01','store_date':None},{'id':100004,'issue_number':'2','volume':{'id':10002},'cover_date':'2023-09-01','store_date':None}],3600)
pack={'title':'Fixture CV Only #1 – 2 (2023)','kind':'bundle','year':2023,'number':'','page':'https://getcomics.org/other-comics/fixture-cv-only-1-2/','tags':[],'listed':int(time.time()),'publisher':''}
plan=server.bundle_plan(pack);assert server.bundle_metadata_ready(plan) and plan['value']['id']==10002,plan
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(pack);source_releases.CACHE.write_text(json.dumps(raw))
stage=downloads.OUT/(pack['title']+'.zip')
with zipfile.ZipFile(stage,'w') as z:
 for n in (1,2):z.writestr(f'Fixture CV Only {n}.cbz',subcomic(n))
result=server.file_download_result(stage,{'kind':'bundle','publisher':'','series':pack['title'],'number':'bundle','year':'2023','release_page':pack['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':2},result
assert server.bundle_plan(pack)['owned']==2
# Unknown metadata must be gated before the external transfer verifier is called.
old=source_releases.verify_extra
source_releases.verify_extra=lambda *a,**k:(_ for _ in ()).throw(AssertionError('Unverified metadata must not reach transfer lookup'))
r,status=server.queue_extra_release({'kind':'bundle','title':'No Such Catalog Fixture #1 – 2 (2023)','page':'https://getcomics.org/other-comics/no-such-catalog-fixture/','year':2023,'publisher':''})
assert r['state']=='temporary' and 'metadata' in r['message'],r
source_releases.verify_extra=old
print('PASS: exact cached Comic Vine-only volume filed; unresolved catalog blocked before any transfer lookup.')

# Registration and following are distinct for bundles, including CV-only and
# multi-publisher metadata. Existing explicit follows must not be removed.
assert server.new_series.is_followed(*first_key)
assert not server.new_series.is_followed(*newkey)
for seg in server.bundle_plan(cross)['segments']:
 f=seg['folder'];assert not server.new_series.is_followed(f['publisher'],f['series'])
cvfolder=server.bundle_plan(pack)['folder']
assert not server.new_series.is_followed(cvfolder['publisher'],cvfolder['series'])
assert server.new_series.tracking(cvfolder['publisher'],cvfolder['series'])
assert server.new_series.set_followed(cvfolder['publisher'],cvfolder['series'],True)
server.materialize_bundle_plan(server.bundle_plan(pack))
assert server.new_series.is_followed(cvfolder['publisher'],cvfolder['series'])
assert all((i['publisher'],i['series'])!=newkey for i in server.new_series.auto_candidates(int(time.time())+172800,100))
print('PASS: new bundle registrations do not subscribe or backfill; single additions still follow and explicit existing follows preserved.')

# A source-matched obscure pack requires a verified direct listing, a
# known publisher tag, exact full numbered range and exhausted catalogs.
obscure={'title':'Fixture Obscure #1 – 2 (1998-1999)','kind':'bundle','year':1998,'number':'','page':'https://getcomics.org/other-comics/fixture-obscure-1-2/','tags':['Other Comics','Indie Press','Non 0-Day'],'listed':int(time.time()),'publisher':''}
assert not server.bundle_plan(obscure)
assert not server.source_bundle_fallback(obscure)
with source_releases.check_conn() as c:
 c.execute('CREATE TABLE IF NOT EXISTS bundle_links(page TEXT PRIMARY KEY,state TEXT NOT NULL,expires INTEGER NOT NULL)')
 c.execute('INSERT OR REPLACE INTO bundle_links VALUES (?,?,?)',(obscure['page'],'matched',int(time.time())+3600))
source_releases.save_bundle_catalog_state(obscure['page'],'unavailable','No match',int(time.time())+3600)
assert server.bundle_download_ready(server.bundle_download_plan(obscure))
raw=json.loads(source_releases.CACHE.read_text());raw['extras'].append(obscure);source_releases.CACHE.write_text(json.dumps(raw))
path=downloads.OUT/(obscure['title']+'.zip')
with zipfile.ZipFile(path,'w') as z:
 z.writestr('Fixture Obscure 01 (1998).cbz',subcomic(1))
 z.writestr('Fixture Obscure 02 (Scanner).cbz',subcomic(2))
result=server.file_download_result(path,{'kind':'bundle','publisher':'','series':obscure['title'],'number':'bundle','year':'1998','release_page':obscure['page']})
assert result['filed'] and result['bundle_result']['counts']=={'imported':2},result
run=result['target']['bundle_run'];assert run['source_only'] and run['source_verified']
assert not server.new_series.is_followed(run['publisher'],run['series'])
assert server.bundle_download_plan(obscure)['owned']==2
with server.db() as c:
 rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(run['publisher'],run['series']))]
assert len(rows)==2 and any('Year unknown' in r['title'] and r['year'] is None for r in rows),rows
gaps=server.source_only_gaps(run['publisher'],run['series'],rows)
assert gaps['unknown_catalog']==1 and gaps['owned']==2 and gaps['catalog_total']==2 and not gaps['missing'],gaps
assert server.year_for('Fixture Obscure Issue 002 (Year unknown)','Fixture Obscure (1998)') is None
assert not bundle_import.target_for({'series':'Fixture Obscure','issue_number':'2','publisher':'Other Press'},'Fixture Obscure 02.cbr',[],run)
assert not bundle_import.target_for({},'Unrelated Comic 02.cbr',[],run)
assert not bundle_import.target_for({},'Fixture Obscure 03.cbr',[],run)
assert not server.source_bundle_fallback({**obscure,'page':'https://getcomics.org/other-comics/no-verification/'})
print('PASS: obscure source-only bundle files two verified identities, unknown year remains unknown, no follow, catalog stays unverified, conflicting identity rejected.')

# Filename-only identities: article omission, punctuation between scan tags,
# legacy date suffix, and partial source packs with a larger printed total.
case={"title":"The Fixture Raven - Night","canonical_title":"The Fixture Raven: Night","series":"The Fixture Raven - Night (1996)","publisher":"Fixture Press","numbers":["1","2","3"],"year":1996,"end_year":1996,"issue_years":{"1":"1996","2":"1996","3":"1996"},"issue_year_options":{"1":["1996"],"2":["1996"],"3":["1996"]}}
assert bundle_import.target_for({},"Fixture Raven - Night #1.cbz",[],case)["number"]=="1"
assert not bundle_import.target_for({},"Fixture Raven - Night Returns #1.cbz",[],case)
case={"title":"Fixture Western","series":"Fixture Western (1960)","publisher":"Fixture Press","numbers":["1","2","3"],"year":1960,"end_year":1961,"source_verified":True,"source_only":True,"source_page":"https://example.invalid/fixture"}
assert bundle_import.target_for({},"Fixture Western 003 (1960) . (c2c).cbr",[],case)["year"]=="1960"
assert bundle_import.target_for({},"Fixture Western 002 (c2c) 1960 - Lead Souvenir.cbr",[],case)["number"]=="2"
assert not bundle_import.target_for({},"Fixture Western 002 (c2c) 1965 - Lead Souvenir.cbr",[],case)
assert bundle_import.target_for({},"Fixture Western 02 (04) (1960) (Scanner).cbz",[],case)["number"]=="2"
assert not bundle_import.target_for({},"Fixture Western 02 (01) (1960) (Scanner).cbz",[],case)
assert not bundle_import.target_for({"series":"Unrelated","issue_number":"2"},"Fixture Western 02 (04) (1960).cbz",[],case)
print("PASS: exact known titles with missing article, legacy scanner punctuation/date, and source-only partial run total; wrong title/year/count rejected.")

# A later digital scan date is not the issue's publication date. Only
# conflicting filename dates with exact embedded + catalog agreement pass.
p={"title":"Fixture Digital Reprint","series":"Fixture Digital Reprint (2009)","publisher":"Fixture Press","numbers":["1"],"year":2009,"end_year":2009,"issue_years":{"1":"2009"},"issue_year_options":{"1":["2009"]}}
m={"series":"Fixture Digital Reprint","issue_number":"1","publisher":"Fixture Press","year":"2009","volume":"2009"}
assert bundle_import.target_for(m,"Fixture Digital Reprint 001 (2014) (Digital).cbz",[],p)["year"]=="2009"
assert bundle_import.target_for(m,"Fixture Digital Reprint #1 (2014) (Digital).cbz",[],p)["year"]=="2009"
assert not bundle_import.target_for({},"Fixture Digital Reprint 001 (2014) (Digital).cbz",[],p)
assert not bundle_import.target_for({**m,"year":"2010"},"Fixture Digital Reprint 001 (2014) (Digital).cbz",[],p)
assert not bundle_import.target_for({**m,"publisher":"Other Press"},"Fixture Digital Reprint 001 (2014) (Digital).cbz",[],p)
assert not bundle_import.target_for(m,"Fixture Digital Reprint 001 (2014).cbz",[],p)
assert not bundle_import.target_for(m,"Fixture Digital Reprint 002 (2014) (Digital).cbz",[],p)
assert not bundle_import.target_for(m,"Fixture Digital Reprint 001 (2007) (Digital).cbz",[],p)
assert not bundle_import.target_for(m,"Fixture Digital Reprint 001 (2014) (Digital).cbz",[],{**p,"source_only":True})
print("PASS: later digital edition date never overrides exact embedded and provider-backed publication identity; mismatches rejected.")

# Bonus Wizard half-issues have their own exact GCD one-shot series.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(901,'Wizard Presents: Fixture Western','Fixture Press; Wizard','fixturepresswizard','wizardpresentsfixturewestern',1996,0,0,1)")
 c.execute("INSERT INTO issue VALUES(901,901,'1/2','1996-00-00','',0,'')")
preferred={"title":"Fixture Western Vol. 2","canonical_title":"Fixture Western","series":"Fixture Western (1996)","publisher":"Fixture Press","numbers":["0","1","2"],"year":1996,"end_year":1997}
assert not server.bundle_bonus_target({},"Different Western 0.5 (Wizard).cbz",preferred)
assert not server.bundle_bonus_target({},"Fixture Western 0.5 (1995) (Wizard).cbz",preferred)
assert not server.bundle_bonus_target({},"Fixture Western 0.5 (Unknown).cbz",preferred)
b=io.BytesIO();img=io.BytesIO();Image.new('RGB',(80,120),'orange').save(img,'JPEG')
with zipfile.ZipFile(b,'w') as z:z.writestr('page.jpg',img.getvalue())
pack=io.BytesIO()
with zipfile.ZipFile(pack,'w') as z:z.writestr('Fixture Western 0.5 (Wizard).cbz',b.getvalue())
pack.seek(0)
with zipfile.ZipFile(pack) as z:
 result=bundle_import.import_zip(z,downloads.OUT,server.db,server.embedded_metadata,server.file_into_series,lambda p:server.render(p,0,True),preferred=preferred,bonus_resolver=server.bundle_bonus_target)
assert result['counts']=={'imported':1},result
with server.db() as c:
 row=dict(c.execute("SELECT * FROM comics WHERE series='Wizard Presents - Fixture Western (1996)'").fetchone())
assert row['year']==1996 and server.comicvine.identity(row,{})[3]=='0.5'
assert not any('Wizard Presents' in x['series'] for x in server.new_series.following())
print("PASS: independently cataloged Wizard bonus half-issue filed separately, no subscription, incorrect titles/years/editions rejected.")

# Unparenthesized of-total and numbered album subtitle conventions.
p={"title":"Fixture Album","canonical_title":"Fixture Album","series":"Fixture Album (2014)","publisher":"Fixture Press","numbers":["1","2"],"year":2014,"end_year":2015,"issue_years":{"1":"2014","2":"2015"},"issue_year_options":{"1":["2014"],"2":["2015"]},"issue_totals":{"1":2,"2":2}}
assert bundle_import.target_for({},"Fixture Album 2 of 2.cbr",[],p)["year"]=="2015"
assert not bundle_import.target_for({},"Fixture Album 2 of 3.cbr",[],p)
assert bundle_import.target_for({},"Fixture Album 02 - A Different Subtitle (2015) (Scanlation).cbr",[],p)["number"]=="2"
assert not bundle_import.target_for({},"Fixture Album Returns 02 - Subtitle (2015).cbr",[],p)
assert not bundle_import.target_for({},"Fixture Album 02 - Subtitle (2014).cbr",[],p)
p={"title":"Fixture Story- Book II - The House","canonical_title":"Fixture Story Book II","series":"Fixture Story Book II (1991)","publisher":"Fixture Press","numbers":["1","2","3"],"year":1991,"end_year":1991,"issue_years":{"1":"1991","2":"1991","3":"1991"},"issue_year_options":{"1":["1991"],"2":["1991"],"3":["1991"]},"issue_totals":{"1":3,"2":3,"3":3},"issue_segments":{"1":"gcd:1","2":"gcd:1","3":"gcd:1"}}
entries=[]
for i in range(1,4):
 name=f"Fixture Story - Book II - {'In The' if i==1 else 'The'} House {i:03} (1991).cbz"
 m={} if i==1 else {"series":"Fixture Story","publisher":"Fixture Press","volume":"1991","issue_number":"1","issue_title":f"Story {i}"}
 entries.append({"name":name,"meta":m,"target":bundle_import.target_for(m,name,[],p)})
assert entries[0]['target'] and not entries[1]['target']
o=bundle_import.repeated_tag_targets(entries,p)
assert sorted(x['number'] for x in o.values())==["2","3"],o
assert not bundle_import.repeated_tag_targets(entries[:2],p)
bad=[{**x} for x in entries];bad[2]['meta']={**bad[2]['meta'],'publisher':'Other Press'}
assert not bundle_import.repeated_tag_targets(bad,p)
bad=[{**x} for x in entries];bad[2]['meta']={**bad[2]['meta'],'issue_title':'Story 2'}
assert not bundle_import.repeated_tag_targets(bad,p)
print("PASS: numbered graphic-album subtitles, plain of-total and exact complete-run repeated default ComicInfo tag correction.")

p={"title":"The Fixture Hero","canonical_title":"Fixture Hero","series":"Fixture Hero (2008)","publisher":"Fixture Press","numbers":["1","2"],"year":2008,"end_year":2009,"issue_years":{"1":"2008","2":"2009"},"issue_year_options":{"1":["2008"],"2":["2009"]}}
assert bundle_import.target_for({},"Fixture Hero 001(Imprint)(2008)(Scan).cbr",[],p)["number"]=="1"
assert bundle_import.target_for({},"Fixture Hero 002(Imprint)(2009)(Scan).cbr",[],p)["number"]=="2"
assert not bundle_import.target_for({},"Fixture Hero 002(Imprint)(2008)(Scan).cbr",[],p)
assert not bundle_import.target_for({},"Fixture Hero 002(Imprint)(2009)(of 4).cbr",[],p)
assert not bundle_import.target_for({},"Fixture Hero Returns 001(Imprint)(2008).cbr",[],p)
print("PASS: exact title-number-year tagged filename with arbitrary tag ordering, wrong years/total rejected.")
# Decoder fallback is constrained to one exact member, its expected size,
# and an existing bounded reader. Test with a synthetic callback.
from unittest.mock import patch
def fake_read(cmd,limit,timeout):
 if 'rar-read.py' in str(cmd):raise OSError('decoder prefix')
 return b'abc'
with patch.object(server,'bounded',fake_read),patch.object(server.shutil,'which',lambda name:'/usr/local/bin/unrar'):
 assert server.read_rar_member('/tmp/sample.cbr','page.jpg',3)==b'abc'
 try:server.read_rar_member('/tmp/sample.cbr','*.jpg',3);assert False
 except OSError:pass
 try:server.read_rar_member('/tmp/sample.cbr','page.jpg',4);assert False
 except OSError:pass
print("PASS: bounded RAR alternate decoder rejects wildcard and size mismatch.")

# Starting/campaign year differs from the exact issue's publication year.
p={"title":"Fixture Campaign","canonical_title":"Fixture Campaign","series":"Fixture Campaign (2021)","publisher":"Fixture Press","numbers":["1","2"],"year":2021,"end_year":2022,"source_verified":True,"source_only":False,"source_page":"https://example.invalid/fixture","issue_segments":{"1":"gcd:1","2":"gcd:1"},"issue_years":{"2":"2022"},"issue_year_options":{"1":[],"2":["2022"]}}
m={"series":"Fixture Campaign","publisher":"Fixture Press","issue_number":"2","volume":"2021","year":"2021"}
assert bundle_import.target_for(m,"Fixture Campaign 002 (2021) (Digital-HD).cbz",[],p)["year"]=="2022"
assert not bundle_import.target_for({},"Fixture Campaign 002 (2021) (Digital-HD).cbz",[],p)
assert not bundle_import.target_for({**m,"publisher":"Other"},"Fixture Campaign 002 (2021).cbz",[],p)
p={**p,"year":2025,"end_year":2025,"series":"Fixture Campaign (2025)","issue_years":{"1":"2025"},"issue_year_options":{"1":["2025"],"2":[]}}
m={"series":"Fixture Campaign","publisher":"Fixture Press","issue_number":"2","year":"2026"}
t=bundle_import.target_for(m,"Fixture Campaign 002 (2025) (Digital-HD).cbz",[],p)
assert t['year']=='2026' and t['bundle_late_year']
assert not bundle_import.target_for({**m,"year":"2027"},"Fixture Campaign 002 (2025).cbz",[],p)
assert not bundle_import.target_for({**m,"issue_number":"1"},"Fixture Campaign 002 (2025).cbz",[],p)
assert not bundle_import.target_for(m,"Fixture Campaign 002 (2025).cbz",[],{**p,'source_only':True})
print("PASS: source-backed campaign start-year label versus verified issue year; bounded later embedded date requires exact identity and missing catalog date.")


# Date-prefix with nested volume label is a catalog-only exact match.
p={'title':'Fixture 2099','canonical_title':'Fixture 2099','series':'Fixture 2099 (1994)','publisher':'Fixture Press','numbers':['1','2'],'year':1994,'end_year':1995,'issue_segments':{'1':'gcd:1','2':'gcd:1'},'issue_years':{'1':'1994','2':'1995'},'issue_year_options':{'1':['1994'],'2':['1995']}}
assert bundle_import.target_for({},'199412 Fixture 2099 v1 001.cbr',[],p)['number']=='1'
assert bundle_import.target_for({},'199501 Fixture 2099 v1 002.cbr',[],p)['year']=='1995'
for n in ('199413 Fixture 2099 v1 001.cbr','199512 Fixture 2099 v1 001.cbr','199412 Fixture 2099 v2 001.cbr','199412 Fixture Returns v1 001.cbr','199412 Fixture 2099 v1 003.cbr'):
 assert not bundle_import.target_for({},n,[],p),n
assert not bundle_import.target_for({},'199412 Fixture 2099 v1 001.cbr',[],{**p,'source_only':True})
# A verified subset can print the larger real series total, not an arbitrary other number.
p={'title':'Fixture Limited','canonical_title':'Fixture Limited','series':'Fixture Limited (2026)','publisher':'Bad Bug Media','numbers':['1','2'],'year':2026,'end_year':2026,'source_only':True,'source_verified':True,'source_page':'https://example.invalid/fixture','issue_totals':{'1':2,'2':2}}
m={'series':'Fixture Limited','publisher':'Bad Bug Midnight','issue_number':'1','year':'2026'}
assert bundle_import.target_for(m,'Fixture Limited 01 (2026).cbz',[],p)
assert not bundle_import.target_for({**m,'publisher':'Unrelated'},'Fixture Limited 01 (2026).cbz',[],p)
m={**m,'issuer_number':'2','issue_number':'2','publisher':'Bad Bug Media'}
assert bundle_import.target_for(m,'Fixture Limited 02 (of 04) (2026).cbz',[],p)
assert not bundle_import.target_for(m,'Fixture Limited 02 (of 01) (2026).cbz',[],p)
assert not bundle_import.target_for(m,'Fixture Limited 02 (of 04) (2026).cbz',[],{**p,'source_only':False})
def fake_listing(cmd,limit,timeout):
 if cmd[0]=='7z':raise OSError('solid legacy RAR')
 return b'Archive: fixture\n\n        Name: folder/page.jpg\n        Type: File\n        Size: 123\n        Flags: solid\n\n        Name: private.jpg\n        Type: File\n        Size: 100\n        Flags: encrypted\n\n        Name: *.jpg\n        Type: File\n        Size: 200\n'
with patch.object(server,'bounded',fake_listing),patch.object(server.shutil,'which',lambda name:'/usr/local/bin/unrar'):
 listing=server.archive_listing('/tmp/fixture.cbr')
 assert 'folder/page.jpg' in listing and 'private.jpg' not in listing and '*.jpg' not in listing
print('PASS: date-prefixed exact catalog identity, verified partial-run label, imprint alias, bounded independent solid RAR listing.')


# Unparenthesized CTC label on exact catalog issue names.
p={'title':'Fixture Blood','canonical_title':'Fixture Blood','series':'Fixture Blood (2010)','publisher':'Fixture Press','numbers':['1','2'],'year':2010,'end_year':2011,'issue_segments':{'1':'gcd:1','2':'gcd:1'},'issue_years':{'1':'2010','2':'2011'},'issue_year_options':{'1':['2010'],'2':['2011']}}
assert bundle_import.target_for({},'Fixture Blood 001 ctc (2010).cbr',[],p)['number']=='1'
assert bundle_import.target_for({},'Fixture Blood 002 CTC (2011).cbr',[],p)['year']=='2011'
for n in ('Fixture Blood 001 ctc (2011).cbr','Fixture Blood 003 ctc (2011).cbr','Fixture Blood Returns 001 ctc (2010).cbr','Fixture Blood 001 arbitrary (2010).cbr'):
 assert not bundle_import.target_for({},n,[],p),n
# Source-only pack stale end-year; exact embedded and filename identity required.
p={'title':'Fixture Later','canonical_title':'Fixture Later','series':'Fixture Later (2022)','publisher':'Fixture Press','numbers':['1','2'],'year':2022,'end_year':2024,'source_only':True,'source_verified':True,'source_page':'https://example.invalid/late-fixture','issue_segments':{'1':'source:fixture','2':'source:fixture'},'issue_year_options':{'1':[],'2':[]}}
m={'series':'Fixture Later','publisher':'Fixture Press','issue_number':'2','year':'2025'}
n='Fixture Later 02 (of 02) (2025) (Digital).cbz'
t=bundle_import.target_for(m,n,[],p);assert t and t['year']=='2025' and t['bundle_late_year'],t
for other in ({},{**m,'publisher':'Other'},{**m,'issue_number':'1'},{**m,'year':'2024'}):
 assert not bundle_import.target_for(other,n,[],p),other
assert not bundle_import.target_for({**m,'year':'2026'},n.replace('2025','2026'),[],p)
assert not bundle_import.target_for(m,n,[],{**p,'issue_year_options':{'2':['2024']}})
print('PASS: exact CTC scan label and verified filename/embedded date beyond stale source-only end-year; conflicting evidence rejected.')


# Catalog-backed translated tome label and exact story-title component.
p={'title':'Fixture Album','canonical_title':'Fixture Album','series':'Fixture Album (2008)','publisher':'Fixture Press','numbers':['1','2'],'year':2008,'end_year':2009,'issue_segments':{'1':'gcd:1','2':'gcd:1'},'issue_years':{'1':'2008','2':'2009'},'issue_year_options':{'1':['2008'],'2':['2009']},'issue_titles':{'1':'First Story','2':'Second Story'}}
assert bundle_import.target_for({},'Fixture Album - T01 - First Story -- Alternate Title (2008) (Digital).cbr',[],p)['number']=='1'
assert bundle_import.target_for({},'Fixture Album - T02 - Alternate Title -- Second Story (2008) (Digital).cbr',[],p)['year']=='2009'
for n in ('Fixture Album - T02 - First Story -- Other (2008) (Digital).cbr','Fixture Album - T02 - Second Story (2007) (Digital).cbr','Fixture Album - T02 - Second Story (2008) (Scan).cbr','Fixture Album - T03 - Second Story (2008) (Digital).cbr'):
 assert not bundle_import.target_for({},n,[],p),n
assert not bundle_import.target_for({},'Fixture Album - T02 - Second Story (2008) (Digital).cbr',[],{**p,'issue_titles':{'1':'Second Story','2':'Second Story'}})
assert bundle_import.target_for({},'Fixture Album 001 (2008) 16p (+cvr a) (Scan).cbr',[],p)['number']=='1'
assert not bundle_import.target_for({},'Fixture Album 001 (2009) 16p (+cvr a).cbr',[],p)
assert not bundle_import.target_for({},'Fixture Album Returns 001 (2008) 16p (+cvr a).cbr',[],p)
assert not bundle_import.target_for({},'Fixture Album 003 (2008) 16p (+cvr a).cbr',[],p)
print('PASS: catalog-backed tome story title and dated scan page-count annotation; wrong story, issue, year, ambiguous title rejected.')


# Older exact numbered source-only bundles may have brace scanner labels.
p={'title':'Fixture Dogs','canonical_title':'Fixture Dogs','series':'Fixture Dogs (1993)','publisher':'Fixture Press','numbers':['1','2','3','4'],'year':1993,'end_year':1994,'source_only':True,'source_verified':True,'source_page':'https://example.invalid/dogs','issue_segments':{'1':'source:fixture','2':'source:fixture','3':'source:fixture','4':'source:fixture'},'issue_totals':{'1':4,'2':4,'3':4,'4':4},'issue_year_options':{'1':[]}}
t=bundle_import.target_for({},'Fixture Dogs 01 (of 4) {scanner}.cbr',[],p);assert t and t['number']=='1' and t['year']=='',t
for n in ('Fixture Dogs 01 (of 1) {scanner}.cbr','Fixture Dogs 05 (of 4) {scanner}.cbr','Other Dogs 01 (of 4) {scanner}.cbr','Fixture Dogs 01 {1999}.cbr'):
 assert not bundle_import.target_for({},n,[],p),n
# Bracketed start year is accepted only when it agrees with the plan
# and the exact issue publication-year validation still succeeds.
p={'title':'Fixture Week - Infinity Comic','canonical_title':'Fixture Week Infinity Comic','series':'Fixture Week Infinity Comic (2026)','publisher':'Fixture Press','numbers':['1','2'],'year':2026,'end_year':2026,'issue_segments':{'1':'gcd:1','2':'gcd:1'},'issue_years':{'1':'2026','2':'2026'},'issue_year_options':{'1':['2026'],'2':['2026']}}
assert bundle_import.target_for({},'Fixture Week - Infinity Comic [2026] 001 (2026) (mobile-scan).cbz',[],p)['number']=='1'
for n in ('Fixture Week - Infinity Comic [2025] 001 (2026).cbz','Fixture Week - Infinity Comic [2026] 001 (2025).cbz','Fixture Week - Infinity Comic [2026] 003 (2026).cbz','Other Week - Infinity Comic [2026] 001 (2026).cbz'):
 assert not bundle_import.target_for({},n,[],p),n
print('PASS: exact curly-brace scan annotation and bracketed series year; conflicting series, issue, total and year rejected.')


# Square-bracket publisher must match the exact verified catalog identity.
p={'title':'Fixture Ducks','canonical_title':'Fixture Ducks','series':'Fixture Ducks (1988)','publisher':'Fixture Press','numbers':['9','10'],'year':1988,'end_year':1990,'issue_segments':{'9':1,'10':1},'issue_years':{'9':'1989','10':'1990'},'issue_year_options':{'9':['1989'],'10':['1990']}}
assert bundle_import.target_for({},'Fixture Ducks 009 [Fixture Press].cbr',[],p)['year']=='1989'
assert not bundle_import.target_for({},'Fixture Ducks 009 [Other Press].cbr',[],p)
assert not bundle_import.target_for({},'Fixture Ducks 011 [Fixture Press].cbr',[],p)
assert not bundle_import.target_for({},'Other Ducks 009 [Fixture Press].cbr',[],p)
# Source-only albums: exact title/number, source proof and advertised year.
p={'title':'Fixture Hero','canonical_title':'Fixture Hero','series':'Fixture Hero (2011)','publisher':'Fixture Press','numbers':['1','2'],'year':2011,'end_year':2011,'source_only':True,'source_verified':True,'source_page':'https://example.invalid/hero','issue_segments':{'1':'source:fixture','2':'source:fixture'},'issue_year_options':{'1':[],'2':[]}}
assert bundle_import.target_for({},'Fixture Hero 01 - Growing Up (2011) (Digital).cbr',[],p)['number']=='1'
for n in ('Other Hero 01 - Growing Up (2011).cbr','Fixture Hero 03 - Growing Up (2011).cbr','Fixture Hero 01 - Growing Up (2012).cbr'):
 assert not bundle_import.target_for({},n,[],p),n
assert not bundle_import.target_for({},'Fixture Hero 01 - Growing Up (2011).cbr',[],{**p,'source_verified':False})
# Actual catalog integration: only the first week of January permits
# an immediately preceding scan label; canonical destination date stays.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(998,'Fixture January','Fixture Press','fixturepress','fixturejanuary',2005,0,0,3)")
 c.execute("INSERT INTO issue VALUES(9981,998,'1','2005-10-01','2005-10-01',0,'')")
 c.execute("INSERT INTO issue VALUES(9982,998,'2','2006-01-05','2006-01-05',0,'')")
 c.execute("INSERT INTO issue VALUES(9983,998,'3','2006-01-08','2006-01-08',0,'')")
a={'title':'Fixture January #1 – 3 (2005)','kind':'bundle','year':2005,'number':'','page':'https://getcomics.org/other-comics/fixture-january-1-3-2005/','tags':[],'listed':int(time.time()),'publisher':'Fixture Press'}
plan=server.bundle_plan(a);assert plan,plan
p={**plan['spec'],'publisher':'Fixture Press','series':'Fixture January (2005)'}
assert bundle_import.target_for({},'Fixture January #2 (2005) (Scan).cbr',[],p)['year']=='2006'
assert not bundle_import.target_for({},'Fixture January #3 (2005) (Scan).cbr',[],p)
print('PASS: exact publisher bracket, source-proven numbered album subtitle, and first-week January scan label with canonical year retained.')

# Revision 21: broad 35-bundle regression batch. All fixtures contain
# metadata only; exact catalog routes and negative cases are asserted.
def r21_plan(title,pub,start,end,years,totals=None,**extra):
 nums=list(years)
 return {'title':title,'canonical_title':title,'series':f'{title} ({start})','publisher':pub,'year':start,'end_year':end,'numbers':nums,'issue_years':years,'issue_year_options':{n:[y] if y else [] for n,y in years.items()},'issue_segments':{n:'gcd:fixture' for n in nums},'issue_totals':{n:totals or len(nums) for n in nums},**extra}
p=r21_plan('Fixture Sitcom','Western',1963,1964,{'1':'1963','2':'1963'})
assert bundle_import.target_for({},'Fixture Sitcom 002 (Gold Key 1963) (c2c) (Scanner) copy.cbz',[],p)['number']=='2'
for n in ('Fixture Sitcom 002 (Other Press 1963) (c2c) copy.cbz','Fixture Sitcom 002 (Gold Key 1964) (c2c) copy.cbz','Other Sitcom 002 (Gold Key 1963) copy.cbz','Fixture Sitcom 003 (Gold Key 1963) copy.cbz'):
 assert not bundle_import.target_for({},n,[],p),n
p=r21_plan('Fixture Squad','Dell',1969,1970,{'1':'1969','2':'1970'})
assert bundle_import.target_for({},'Fixture Squad 02 [Dell] (1970) c2c.cbr',[],p)['number']=='2'
assert not bundle_import.target_for({},'Fixture Squad 02 [Other] (1970) c2c.cbr',[],p)
assert not bundle_import.target_for({},'Fixture Squad 02 [Dell] (1969) c2c.cbr',[],p)
p=r21_plan('Fixture Resurrection','Oni Press',2007,2008,{'1':'2007','2':'2008'})
assert bundle_import.target_for({},'Fixture Resurrection 002 [Oni] (2008) (Scan).cbr',[],p)['number']=='2'
assert not bundle_import.target_for({},'Fixture Resurrection 002 [Oni] (2007) (Scan).cbr',[],p)
p=r21_plan('Fixture Nation','DC Comics',2012,2013,{'1':'2012','2':'2013'})
assert bundle_import.target_for({},'Fixture Nation 001 c2c (2012) (Scan).cbr',[],p)['number']=='1'
assert not bundle_import.target_for({},'Fixture Nation 001 c2c (2013) (Scan).cbr',[],p)
print('PASS: dated publisher/imprint tags, copy suffix, bracketed publishers and bare c2c label; wrong publisher/title/number/year rejected.')

p=r21_plan('Fixture Hellboy - Seed','Dark Horse',1994,1994,{str(i):'1994' for i in range(1,5)})
for i in range(1,5):
 n=f'#{i}.cbr'
 assert bundle_import.target_for({},n,[],p,member_path=f'Fixture Hellboy - Seed 01-04/{n}')['number']==str(i)
for path in ('Wrong Title 01-04/#1.cbr','Fixture Hellboy - Seed 01-05/#1.cbr','#1.cbr'):
 assert not bundle_import.target_for({},'#1.cbr',[],p,member_path=path)
assert not bundle_import.target_for({},'#5.cbr',[],p,member_path='Fixture Hellboy - Seed 01-04/#5.cbr')
assert not bundle_import.target_for({'series':'Other'},'#1.cbr',[],p,member_path='Fixture Hellboy - Seed 01-04/#1.cbr')
assert not bundle_import.target_for({},'#1.cbr',[],{**p,'source_only':True},member_path='Fixture Hellboy - Seed 01-04/#1.cbr')
print('PASS: bare issue number in exact complete-run parent directory, unrelated title and incomplete range rejected.')

p=r21_plan('Brightest Day Aftermath: The Search for Swamp Thing','DC Comics',2011,2011,{str(i):'2011' for i in range(1,4)})
for i in range(1,4):
 assert bundle_import.target_for({},f'Brightest Day Aftermath - The Search {i:02} (of 03) (2011) (2 covers).cbr',[],p)['number']==str(i)
assert not bundle_import.target_for({},'Brightest Day Aftermath - The Search 01 (of 03) (2011).cbr',[],{**p,'publisher':'Other'})
assert not bundle_import.target_for({},'Brightest Day Aftermath - The Search 01 (of 03) (2010).cbr',[],p)
assert not bundle_import.target_for({},'Brightest Day Aftermath - The Search Returns 01 (of 03) (2011).cbr',[],p)
p=r21_plan('Bongo Comics Presents Radioactive Man','Bongo',2000,2004,dict(zip(map(str,range(1,10)),['2000','2001','2001','2001','2002','2002','2003','2004','2004'])))
for i,a in enumerate([100,222,136,4,575,106,7,8,197],1):
 n=f'Radioactive Man {i:03} ({a:03}) ({p["issue_years"][str(i)]}) (digital).cbr'
 assert bundle_import.target_for({},n,[],p)['number']==str(i),n
assert not bundle_import.target_for({},'Radioactive Man 001 (999) (2000) (digital).cbr',[],p)
assert not bundle_import.target_for({},'Radioactive Man 001 (100) (2001) (digital).cbr',[],p)
assert not bundle_import.target_for({'issue_number':'2'},'Radioactive Man 001 (100) (2000) (digital).cbr',[],p)
assert not bundle_import.target_for({},'Radioactive Man 001 (100) (2000) (digital).cbr',[],{**p,'year':1993})
print('PASS: exact scoped shortened titles and alternate printed issue numbers; arbitrary abbreviation and contradictory numbering rejected.')

for title,count in [('Fixture Other/Half',2),('Fixture Jewel Thief',3)]:
 p=r21_plan(title,'Fixture Press',2026,2026,{'1':'2026','2':'2026'},totals=count)
 for i in (1,2):
  m={'series':title,'issue_number':str(i),'year':'2026','publisher':'Fixture Press','volume':'2026'}
  n=f'{title.replace("/","-")} {i:02} (of 05) (2026) (Limited Series) (Scan).cbz'
  assert bundle_import.target_for(m,n,[],p)['number']==str(i)
  for wrong in ({},{**m,'publisher':'Other'},{**m,'volume':'2025'},{**m,'issue_number':'3'},{**m,'year':'2025'}):
   assert not bundle_import.target_for(wrong,n,[],p),wrong
  assert not bundle_import.target_for(m,n.replace('(Limited Series)','(Scan)'),[],p)
print('PASS: partial catalog for current limited series with full embedded identity; no blind acceptance of scan totals.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(21001,'Fixture Beetle','Fixture Press','fixturepress','fixturebeetle',1967,0,0,5)")
 c.execute("INSERT INTO issue VALUES(210011,21001,'5','1968-11-00','1968',0,'')")
 c.execute("INSERT INTO series VALUES(21002,'Fixture Annie Treasury Edition','Marvel','marvel','fixtureannietreasuryedition',1982,0,0,1)")
 c.execute("INSERT INTO issue VALUES(210021,21002,'1','1982-06-15','1982-06-15',0,'')")
 c.execute("INSERT INTO series VALUES(21003,'Fixture Resurrection','Oni Press','onipress','fixtureresurrection',2007,0,0,6)")
 c.execute("INSERT INTO series VALUES(21004,'Fixture Resurrection Annual','Oni Press','onipress','fixtureresurrectionannual',2008,0,0,1)")
 c.execute("INSERT INTO issue VALUES(210041,21004,'[nn]','2008-10-29','2008-10-29',0,'')")
p=r21_plan('Fixture Beetle','Fixture Press',1967,1967,{'5':None,'6':None},source_only=True,source_verified=True,source_page='https://example.invalid/beetle')
m={'series':'Fixture Beetle','issue_number':'5','year':'1968','publisher':'Fixture Press','volume':'5'}
n='Fixture Beetle v5 005 (1967) (digital).cbz'
t=bundle_import.target_for(m,n,[],p);assert t and t['year']=='1968' and t['bundle_late_year'],t
for wrong in ({**m,'series':'Other'},{**m,'issue_number':'6'},{**m,'publisher':'Other'},{**m,'volume':'4'},{**m,'year':'1969'}):
 assert not bundle_import.target_for(wrong,n,[],p),wrong
assert not bundle_import.target_for(m,n.replace('v5','v4'),[],p)
print('PASS: source pack with omitted later publication date independently confirmed by exact local catalog and embedded volume.')

p=r21_plan('Fixture Annie','Marvel',1982,1982,{'1':'1982','2':'1982'})
n='Fixture Annie Treasury Edition (Marvel 1982) (Scan).cbz'
assert server.catalog_extra_edition({},n,p)[0]['name']=='Fixture Annie Treasury Edition'
assert server.catalog_extra_edition({},n.replace('Marvel','Other'),p) is None
assert server.catalog_extra_edition({},n.replace('1982','1983'),p) is None
assert server.catalog_extra_edition({'series':'Other'},n,p) is None
p=r21_plan('Fixture Resurrection','Oni Press',2007,2008,{'1':'2007','2':'2008'})
n='Fixture Resurrection v1 Annual 01 (2008) (Scan).cbr'
assert server.catalog_extra_edition({},n,p)[0]['name']=='Fixture Resurrection Annual'
assert server.catalog_extra_edition({},n.replace('v1','v2'),p) is None
assert server.catalog_extra_edition({},n.replace('01','02'),p) is None
assert server.catalog_extra_edition({},n.replace('2008','2009'),p) is None
assert server.catalog_extra_edition({'publisher':'Other'},n,p) is None
print('PASS: catalog-verified treasury and annual filed as distinct one-shots, not discarded or assigned to the numbered run.')

# A shortened, fully cataloged run may be printed as one issue longer.
p=r21_plan('Fixture Crawling','Fixture Press',2013,2013,{str(i):'2013' for i in range(1,5)})
for i in (1,2,3):
 n=f'Fixture Crawling {i:02} (of 05) (2013) (Scan).cbr'
 assert bundle_import.target_for({},n,[],p,member_path=f'Fixture Crawling 01-04 (2013)/{n}')['number']==str(i)
 assert not bundle_import.target_for({},n,[],p)
 assert not bundle_import.target_for({},n,[],p,member_path=f'Other Crawling 01-04 (2013)/{n}')
 assert not bundle_import.target_for({},n.replace('2013','2014'),[],p,member_path=f'Fixture Crawling 01-04 (2013)/{n}')
 assert not bundle_import.target_for({},n.replace('of 05','of 06'),[],p,member_path=f'Fixture Crawling 01-04 (2013)/{n}')
print('PASS: one-larger printed intended run total with exact complete catalog and parent range; wrong title, date, range and larger count rejected.')

# A dated full-run directory can establish a unique catalog issue year
# even when the individual number-only scan omits date and ComicInfo.
p=r21_plan('Fixture Silver','Pacific Comics',1983,1984,{'1':'1983','2':'1984'})
p['issue_years'].pop('1')
n='Fixture Silver 001.cbr'
assert bundle_import.target_for({},n,[],p,member_path='Fixture Silver 001-002 (1983-1984)/'+n)['year']=='1983'
for path in ('Fixture Silver 001-002/'+n,'Fixture Silver 001-002 (1982-1984)/'+n,'Fixture Silver 001-003 (1983-1984)/'+n,'Other Silver 001-002 (1983-1984)/'+n):
 assert not bundle_import.target_for({},n,[],p,member_path=path),path
assert not bundle_import.target_for({},n,[],{**p,'issue_year_options':{'1':['1983','1984']}},member_path='Fixture Silver 001-002 (1983-1984)/'+n)
assert server.comicvine.publisher('Western Publishing')==server.comicvine.publisher('Western')
assert server.comicvine.publisher('Antartic Press')==server.comicvine.publisher('Antarctic Press')
print('PASS: undated member with dated exact complete-run directory and unique catalog year; ambiguous year and wrong parent rejected; verified publisher spellings normalized.')

# Revision 24: scanner annotation permutations, album subtitles, cataloged
# anthology bonus issues and exact known publisher abbreviations.
p=r21_plan('Fixture Animation','DC Comics',1997,1999,{'1':'1997','2':'1998','3':'1999'})
def parent(name):return 'Fixture Animation 001-003 (1997-1999)/'+name
for name,n,y in [
 ('Fixture Animation 001 [DC] (Scanner) c2c.cbr','1','1997'),
 ('Fixture Animation 002 c2c [DC 1998] (Scanner).cbr','2','1998'),
 ('Fixture Animation 002 DC Jun 1998 C2C.cbz','2','1998'),
 ('Fixture Animation 003 c2c (Scanner).cbr','3','1999')]:
 t=bundle_import.target_for({},name,[],p,member_path=parent(name));assert t and (t['number'],t['year'])==(n,y),name
for name in ('Fixture Animation 002 c2c [Other 1998] (Scanner).cbr','Fixture Animation 002 c2c [DC 1999] (Scanner).cbr','Fixture Animation 004 c2c [DC 1999] (Scanner).cbr','Other Animation 002 c2c [DC 1998] (Scanner).cbr'):
 assert bundle_import.target_for({},name,[],p,member_path=parent(name)) is None,name
name='Fixture Animation 001 [DC] (Scanner) c2c.cbr'
assert not bundle_import.target_for({},name,[],p,member_path='Other 001-003 (1997-1999)/'+name)
assert not bundle_import.target_for({'issue_number':'2'},name,[],p,member_path=parent(name))
print('PASS: legacy bracket/publisher/month/cover-to-cover permutations only inside exact dated full catalog run; wrong publisher/date/title/number rejected.')

p=r21_plan('Fixture Bank','Fixture Press',2025,2025,{'1':'2025','2':'2025'})
for name,n in [('Fixture Bank 01 - The Insider (Fixture Press 2025) (webrip).cbr','1'),('Fixture Bank 002-Impulse (2025).cbr','2'),('Fixture Bank 002 (2025) - [Scanner] The Bop.cbr','2')]:
 path='Fixture Bank 01-02 (2025)/'+name
 assert bundle_import.target_for({},name,[],p,member_path=path)['number']==n,name
for name in ('Fixture Bank 01 - The Insider (Other Press 2025) (webrip).cbr','Fixture Bank 01 - The Insider (Fixture Press 2024) (webrip).cbr','Fixture Bank 03 - The Insider (Fixture Press 2025) (webrip).cbr'):
 assert not bundle_import.target_for({},name,[],p,member_path='Fixture Bank 01-02 (2025)/'+name),name
print('PASS: tightly scoped exact numbered story subtitles and combined imprint/year tags; contradictory publisher/date rejected.')

p=r21_plan('Fixture Origins','Action Lab Comics',2017,2017,{'1':'2017','2':'2017'})
m={'series':'Fixture Origins','issue_number':'2','year':'2017','publisher':'Action Lab'}
assert bundle_import.target_for(m,'Fixture Origins 002 (2017).cbz',[],p)['number']=='2'
assert not bundle_import.target_for({**m,'publisher':'Other'},'Fixture Origins 002 (2017).cbz',[],p)
print('PASS: exact Action Lab publisher abbreviation, unrelated publishers rejected.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(24001,'Fixture Anthology','Dell','dell','fixtureanthology',1942,0,0,1000)")
 c.execute("INSERT INTO issue VALUES(240011,24001,'937','1958-09-00','1958',0,'Fixture & Friends')")
p=r21_plan('Fixture and Friends','Dell',1960,1962,{'1':None,'2':None},source_only=True,source_verified=True,source_page='https://example.invalid/friends')
name='Fixture Anthology 937 (Fixture and Friends) (1958) (Dell) (c2c).cbr'
t=server.catalog_titled_bonus({},name,p);assert t and (t[0]['name'],t[1],t[2])==('Fixture Anthology','937','1958')
for wrong in (name.replace('937','938'),name.replace('1958','1959'),name.replace('(Dell)','(Other)'),name.replace('Fixture and Friends','Other Friends')):
 assert not server.catalog_titled_bonus({},wrong,p),wrong
assert not server.catalog_titled_bonus({'series':'Other'},name,p)
assert not server.catalog_titled_bonus({},name,{**p,'source_verified':False})
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(24002,'Fixture Anthology','Dell','dell','fixtureanthology',1950,0,0,1000)")
 c.execute("INSERT INTO issue VALUES(240021,24002,'937','1958-09-00','1958',0,'Fixture and Friends')")
assert not server.catalog_titled_bonus({},name,p)
print('PASS: exact independently cataloged anthology issue, correct printed issue/date/title/publisher; ambiguous or unrelated editions held.')

p=r21_plan('Fixture Later','Fixture Press',2024,2026,{'1':'2024','2':'2024','3':'2025','4':'2025'},source_verified=True,source_page='https://example.invalid/later')
bad={'series':'Fixture Later : Other Story','year':'2023','publisher':'Different Press','issue_number':None}
assert not bundle_import.target_for(bad,'Fixture Later 002 (2023) (digital).cbz',[],p,member_path='Fixture Later 01-04 (2024-2026)/Fixture Later 002 (2023) (digital).cbz')
print('PASS: contradictory original digital edition title, publisher and date remain held, never force-filed.')

# Revision 25: full catalog spans and scanner labels retain the canonical year.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(25001,'Fixture Magic','DC','dccomics','fixturemagic',1990,0,0,4)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(250011,25001,'1','1990-11-22','1990-11-22',0,''),(250012,25001,'2','1990-12-06','1990-12-06',0,''),(250013,25001,'3','1991-03-28','1991-03-28',0,''),(250014,25001,'4','1991-06-00','1991-05-02',0,'')])
p=server.bundle_plan({'title':'Fixture Magic #1 – 4 (1990)','kind':'bundle','publisher':'DC Comics'})
assert p and p['spec']['issue_years']['2']=='1990' and p['spec']['issue_year_options']['2']==['1990','1991'] and p['spec']['issue_label_years']['2']==['1991'],p
p={**p['spec'],'publisher':'DC Comics','series':'Fixture Magic (1990)'}
assert bundle_import.target_for({},'Fixture Magic 02 (of 04) (1991) (digital-Empire).cbr',[],p)['year']=='1990'
assert not bundle_import.target_for({},'Fixture Magic 02 (of 04) (1992).cbr',[],p)
print('PASS: whole-run expanded catalog endpoint allows a verified November/December following-year scan label; canonical year retained.')

p=r21_plan('Fixture Versus Rival III','DC Comics',1997,1998,{'1':'1997','2':'1997','3':'1998','4':'1998'})
name='Fixture vs Rival III 004 (1997).cbr'
path='Fixture vs Rival III 001-004 (1997)/'+name
assert bundle_import.target_for({},name,[],p,member_path=path)['year']=='1998'
for wrong in ('Fixture vs Rival III 001-003 (1997)/'+name,'Other 001-004 (1997)/'+name,'Fixture vs Rival III 001-004 (1996)/'+name):
 assert not bundle_import.target_for({},name,[],p,member_path=wrong),wrong
assert not bundle_import.target_for({'year':'1997'},name,[],p,member_path=path)
assert not bundle_import.target_for({},name,[],{**p,'issue_year_options':{'4':['1998','1999']}},member_path=path)
print('PASS: exact versus/vs alias and dated complete pack series-start label; unique following-year catalog only, wrong directory or embedded date rejected.')

p=r21_plan('Fixture Gladiators','DC Comics',1993,1993,{'1':'1993','2':'1993','3':'1993','4':'1993'})
name='Fixture Gladiators #01 of 04 [1993] (Scanner).cbz'
assert bundle_import.target_for({},name,[],p,member_path='Fixture Gladiators 01-04 (1993)/'+name)['number']=='1'
for wrong in (name.replace('of 04','of 06'),name.replace('[1993]','[1994]'),name.replace('#01','#05')):
 assert not bundle_import.target_for({},wrong,[],p,member_path='Fixture Gladiators 01-04 (1993)/'+wrong),wrong
p=r21_plan('Fixture Mask','DC Comics',1997,1997,{'1':'1997','2':'1997'},source_verified=True,source_page='https://example.invalid/mask')
p['issue_years'].pop('1')
name='Fixture Mask 01 (of 2).cbr'
assert bundle_import.target_for({},name,[],p,member_path='Fixture Mask 01-02/'+name)['year']=='1997'
assert not bundle_import.target_for({},name,[],{**p,'source_verified':False},member_path='Fixture Mask 01-02/'+name)
assert not bundle_import.target_for({},name,[],p,member_path='Other 01-02/'+name)
print('PASS: bracketed year and plain of-total, undated exact single-year source-verified full-run directory with one catalog date; conflicting range/date rejected.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(25002,'Fixture Versus Rival II: Battle','DC; Dark Horse','dcdarkhorse','fixtureversusrivaliibattle',1994,0,0,2)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(250021,25002,'1','1994-12-00','1994-10-13',0,''),(250022,25002,'2','1995-03-00','1995-01-19',0,'')])
p=r21_plan('Fixture Versus Rival II – Battle','DC Comics',1994,1994,{'1':None,'2':None},source_only=True,source_verified=True,source_page='https://example.invalid/copub',
 issue_targets={n:{'publisher':'DC Comics','series':'Fixture Versus Rival II Battle (1994)'} for n in ('1','2')})
q=server.enrich_copublished_run(p)
assert q['catalog_copublished'] and not q['source_only'] and q['issue_targets']==p['issue_targets'] and q['issue_years']=={'1':'1994','2':'1995'},q
name='Fixture vs Rival II - Battle 001 (1994).cbr';path='Fixture vs Rival II - Battle 001-002 (1994)/'+name
meta={'series':'Fixture Versus Rival II: Battle','issue_number':'1','publisher':'DC Comics','year':'1993'}
assert bundle_import.target_for(meta,name,[],q,member_path=path)['year']=='1994'
for wrong in ({**meta,'publisher':'Other'},{**meta,'series':'Other'},{**meta,'issue_number':'2'},{**meta,'year':'1992'},{**meta,'volume':'1993'}):
 assert not bundle_import.target_for(wrong,name,[],q,member_path=path),wrong
name='Fixture vs Rival II - Battle 002 (1994).cbr'
assert bundle_import.target_for({},name,[],q,member_path='Fixture vs Rival II - Battle 001-002 (1994)/'+name)['year']=='1995'
assert server.enrich_copublished_run({**p,'publisher':'Marvel'})=={**p,'publisher':'Marvel'}
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(25003,'Fixture Versus Rival II: Battle','DC; Another','dcanother','fixtureversusrivaliibattle',1994,0,0,2)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(250031,25003,'1','1994-12-00','1994-10-13',0,''),(250032,25003,'2','1995-03-00','1995-01-19',0,'')])
assert server.enrich_copublished_run(p)==p
print('PASS: unique complete co-publisher catalog enriches the existing route without moving files; prior embedded year only with exact identity, mismatches and ambiguous co-publishers held.')

# Revision 26: composable legacy scanner labels and explicit fractional bonus.
p=r21_plan('Fixture Shadow','Dark Horse',1994,1994,{'1':'1994','2':'1994'})
n='Fixture Shadow 01 (of 2) [Dark Horse] (1994) (Scanner-DCP) c2c.cbr'
assert bundle_import.target_for({},n,[],p)['number']=='1'
for wrong in (n.replace('of 2','of 7'),n.replace('[Dark Horse]','[Other]'),n.replace('(1994)','(1993)'),n.replace(' 01 ',' 03 ')):
 assert not bundle_import.target_for({},wrong,[],p),wrong
p=r21_plan('Fixture Play','IDW Publishing',2010,2011,{'1':'2010','2':'2011'})
n='Fixture Play 02 (of 02) [IDW] (2011) (digital-Empire).cbz'
assert bundle_import.target_for({},n,[],p)['number']=='2'
assert not bundle_import.target_for({'publisher':'Other'},n,[],p)
print('PASS: composite run-total, publisher bracket, year, and scanner label; exact date, publisher and count required.')

p=r21_plan('Fixture Zone','Marvel',2012,2013,{'1':'2012','2':'2013'})
n='Fixture Zone 02 (of 02) (2012) (digital-HD) (Zone-Empire).cbr'
ctx='Fixture Zone 01-02 (2012) (digital-HD) (Zone-Empire)/'
assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['year']=='2013'
assert not bundle_import.target_for({},n.replace('of 02','of 09'),[],p,member_path=ctx+n)
assert not bundle_import.target_for({},n,[],p,member_path='Fixture Zone 01-02 (2011) (digital-HD)/'+n)
p=r21_plan('Fixture Artists','DC Comics',1983,1983,{'1':'1983','2':'1983'})
n='Fixture Artists 001 - Example Story (1983) 36p.cbr'
assert bundle_import.target_for({},n,[],p,member_path='Fixture Artists 001-002 (1983)/'+n)['number']=='1'
assert not bundle_import.target_for({},n,[],p,member_path='Other Artists 001-002 (1983)/'+n)
assert not bundle_import.target_for({},'Fixture Artists 001 (1984) c2c (Scanner).cbr',[],p)
assert bundle_import.target_for({},'Fixture Artists 001 (1983) c2c (Scanner).cbr',[],p)['number']=='1'
print('PASS: full dated parent with multiple scanner tags, exact total and next-year catalog; story subtitle/page count and trailing cover-to-cover labels.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(26001,'Fixture Shooter','London Night Studios','londonnightstudios','fixtureshooter',1996,0,0,5)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(260011,26001,'0','1997-05-10','',0,''),(260012,26001,'1','1996-05-00','1996',0,''),(260013,26001,'1/2','1996-09-00','',0,''),(260014,26001,'2','1996-07-00','',0,''),(260015,26001,'3','1996-08-00','',0,'')])
p=r21_plan('Fixture Shooter','London Night Studios',1996,1997,{'0':'1997','1':'1996','2':'1996','3':'1996'},totals=5)
p['issue_segments']={n:'gcd:26001' for n in p['numbers']}
n='Fixture Shooter 000.5 (1996) (Scanner).cbr'
assert server.catalog_fractional_bonus({},n,p)['number']=='0.5'
for wrong in (n.replace('1996','1997'),n.replace('Shooter','Other'),n.replace('000.5','000.7')):
 assert not server.catalog_fractional_bonus({},wrong,p),wrong
assert not server.catalog_fractional_bonus({'publisher':'Other'},n,p)
assert not server.catalog_fractional_bonus({},n,{**p,'issue_segments':{num:'gcd:26002' for num in p['numbers']}})
print('PASS: explicit fractional bonus matches unique exact catalog volume, publisher, number, and date; ambiguous or unrelated editions held.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(26002,'Fixture Finder: Killer''s Lust','London Night Studios','londonnightstudios','fixturefinderkillerslust',1997,0,0,3)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(260021,26002,'1','1997-02-00','',0,''),(260022,26002,'2','1997-03-00','',0,''),(260023,26002,'3','1997-05-00','',0,'')])
p=r21_plan('Fixture Finder – Killer Lust','London Night Studios',1997,1997,{'1':'1997','2':'1997'})
n="Fixture Finder - Killer's Lust 001 (London Night - 1997) (Scanner-HD).cbr"
assert bundle_import.target_for({},n,[],p)['number']=='1'
assert not bundle_import.target_for({},n.replace('London Night','Other'),[],p)
assert not bundle_import.target_for({},n.replace('Killer','Other'),[],p)
assert not bundle_import.target_for({},n,{},{**p,'publisher':'Other'})
assert not bundle_import.target_for({},n,[],{**p,'source_only':True})
print('PASS: exact catalog-confirmed possessive title alias and known publisher abbreviation; unsupported titles/labels rejected.')

p=r21_plan('Fixture Unnumbered','Marvel',1984,1985,{'1':'1984','2':'1985'})
n='Fixture Unnumbered (1984) (Scanner).cbr'
assert not bundle_import.target_for({},n,[],p,member_path='Fixture Unnumbered 01-02 (1984-1985)/'+n)
assert not server.catalog_fractional_bonus({},n,p)
print('PASS: unnumbered same-title graphic-novel edition never assumed to be missing numbered issue.')

# Revision 27: old scanner names and exact publisher identity.
p=r21_plan('Fixture Mystery','Ace Magazines [1940s-1950s]',1951,1952,{'1':'1951','2':'1951','3':'1952'})
ctx='Fixture Mystery (Ace)(1951)(c) 01-03/'
for n,num in [('Fixture Mystery 001 1951 02.Ace c2c.Cimmerian32.cbz','1'),('Fixture Mystery 002 1951 36pg Ace JVJ Geo.cbz','2'),('Fixture Mystery 003 (1952) 36pg Ace (JVJ-Geo).cbz','3'),('Fixture Mystery 003 [Ace Magazines].cbr','3')]:
 assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['number']==num,n
for n in ('Fixture Mystery 001 Ace 1954.cbz','Fixture Mystery 001 Other 1951.cbz','Fixture Mystery 004 Ace 1951.cbz'):
 assert not bundle_import.target_for({},n,[],p,member_path=ctx+n),n
n='Fixture Mystery 001 Ace 1951.cbz'
assert not bundle_import.target_for({},n,[],p,member_path='Fixture Mystery (Other)(1951)(c) 01-03/'+n)
p=r21_plan('Fixture Bells','Quality Comics',1954,1956,{'1':'1954','2':'1955','3':'1956'})
ctx='Fixture Bells (Quality)(1954)(c) 01-03/'
for n,num in [('Fixture Bells 001 Quality Feb 1954 JVJ-Rangerhouse-Soothsayr+a nonny moose.cbz','1'),('Fixture Bells 002 Titansfan RH DaveH.cbz','2'),('Fixture Bells 003 c2c Cvr Upgrade Qualty Dec 1956 ABPC K.cbz','3')]:
 assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['number']==num,n
assert not bundle_import.target_for({},'Fixture Bells 002 Random Other Book.cbz',[],p,member_path=ctx+'Fixture Bells 002 Random Other Book.cbz')
print('PASS: exact catalog-scoped vintage dates, publisher aliases, page count and scanner credits; conflicting date, publisher and range held.')

p=r21_plan('The Fixture Project','DC Comics',1996,1996,{'1':'1996','2':'1996'})
n='22249 Fixture Project 1 (1996) c2c (DC).cbz'
assert bundle_import.target_for({},n,[],p,member_path='Fixture Project, The (Paradox)(1996)(c) 01-02/'+n)['number']=='1'
assert not bundle_import.target_for({},n,[],p,member_path='Other Project, The (Paradox)(1996)(c) 01-02/'+n)
p=r21_plan('Fixture Days','Western',1979,1980,{'1':'1979','2':'1980'})
n='Fixture Days 01 [Whitman] (Mar 1979) (C-3PO Scan).cbr'
assert bundle_import.target_for({},n,[],p)['number']=='1'
assert not bundle_import.target_for({},n.replace('Whitman','Other'),[],p)
assert bundle_import.target_for({},'Fixture Days 02 [1980] (Scanner).cbz',[],p)['number']=='2'
print('PASS: scoped scanner reference prefix, reversed article, dated imprint and bracketed year; wrong publisher rejected.')

# Page category's publisher must yield to a unique exact complete catalog
# when there is no matched category publisher and source listing is verified.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(27001,'Fixture Rose','Eclipse','eclipse','fixturerose',1983,0,0,2)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(270011,27001,'1','1983-01-00','1982-10',0,''),(270012,27001,'2','1983-11-00','1983-05',0,'')])
item={'title':'Fixture Rose #1 – 2 (1983)','kind':'bundle','publisher':'DC Comics','page':'https://getcomics.org/dc/fixture-rose/','year':1983}
old=r21_plan('Fixture Rose','DC Comics',1983,1983,{'1':None,'2':None},source_only=True,source_verified=True,source_page=item['page'],issue_targets={n:{'publisher':'DC Comics','series':'Fixture Rose (1983)'} for n in ('1','2')})
record={'publisher':'DC Comics','series':'Fixture Rose (1983)','run':old}
plan=server.source_bundle_fallback(item,records={item['page']:record},states={})
assert plan['value']['publisher']=='Eclipse' and plan['corrected_source_record']==old and plan['spec']['source_verified']
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(27002,'Fixture Rose','Other','other','fixturerose',1983,0,0,2)")
 c.executemany("INSERT INTO issue VALUES(?,?,?,?,?,?,?)",[(270021,27002,'1','1983-01-00','',0,''),(270022,27002,'2','1983-11-00','',0,'')])
assert server.exact_bundle_catalog_without_hint(item,old) is None
print('PASS: unique authoritative exact full catalog can correct source categories; competing complete publishers remain ambiguous.')

# Corrected-route cleanup never removes a nonidentical prior file.
oldfolder=server.ROOT/'DC Comics'/'Fixture Rose (1983)';newfolder=server.ROOT/'Eclipse'/'Fixture Rose (1983)'
oldfolder.mkdir(parents=True,exist_ok=True);newfolder.mkdir(parents=True,exist_ok=True)
for root in (oldfolder,newfolder):
 (root/'Fixture Rose Issue 001 (1983).cbz').write_bytes(comic(1))
(oldfolder/'Fixture Rose Issue 002 (1983).cbz').write_bytes(comic(1))
(newfolder/'Fixture Rose Issue 002 (1983).cbz').write_bytes(comic(2))
server.make_index()
run={**old,'source_only':False,'publisher':'Eclipse','issue_targets':{n:{'publisher':'Eclipse','series':'Fixture Rose (1983)'} for n in ('1','2')}}
assert server.remove_verified_wrong_route_duplicates(old,run)==1
assert not (oldfolder/'Fixture Rose Issue 001 (1983).cbz').exists() and (newfolder/'Fixture Rose Issue 001 (1983).cbz').is_file()
assert (oldfolder/'Fixture Rose Issue 002 (1983).cbz').is_file()
print('PASS: corrected publisher removes only byte-identical verified prior copies; different contents preserved.')

# Later digital scan must independently match several sequential pages and
# the cover of the catalog-verified sibling; different issues fail.
import random
def pattern_archive(path,seed):
 rng=random.Random(seed)
 with zipfile.ZipFile(path,'w') as z:
  for i in range(10):
   im=Image.new('L',(100,150));grid=Image.new('L',(12,12));grid.putdata([rng.randrange(20,235) for _ in range(144)]);im=grid.resize((100,150));b=io.BytesIO();im.save(b,'JPEG',quality=85);z.writestr(f'{i:02}.jpg',b.getvalue())
with tempfile.TemporaryDirectory() as d:
 a=pathlib.Path(d)/'a.cbz';b=pathlib.Path(d)/'b.cbz';other=pathlib.Path(d)/'other.cbz'
 pattern_archive(a,1);pattern_archive(b,1);pattern_archive(other,2)
 assert server.bundle_same_issue_images(a,b) and not server.bundle_same_issue_images(a,other)
 p=r21_plan('Fixture Visual','DC Comics',1951,1952,{'1':'1951','2':'1952'})
 later='Fixture Visual 001(2016)(Digital)(Scanner).cbz';dated='Fixture Visual 001 (1951).cbz'
 e=[{'name':dated,'meta':{},'path':a,'member_path':'Fixture Visual 01-02 (1951-1952)/'+dated,'target':bundle_import.target_for({},dated,[],p)}, {'name':later,'meta':{},'path':b,'member_path':'Fixture Visual 01-02 (1951-1952)/'+later,'target':None}]
 assert bundle_import.verified_digital_duplicates(e,p,server.bundle_same_issue_images)[later]['number']=='1'
 e[1]['path']=other;assert not bundle_import.verified_digital_duplicates(e,p,server.bundle_same_issue_images)
 e[1]['path']=b;e[1]['meta']={'issue_number':'2'};assert not bundle_import.verified_digital_duplicates(e,p,server.bundle_same_issue_images)
print('PASS: later-dated duplicate requires exact numbered sibling plus matching cover and sequential interior pages; unrelated issue/contradictory tags rejected.')

# Revision 28: catalog-scoped scan aliases, actual graphic-novel volumes,
# and bounded syntax for page counts and alternate scan labels.
p=r21_plan('Grendel Tales: The Devil May Care','Dark Horse',1995,1996,{'1':'1995','2':'1996'})
assert bundle_import.target_for({},'Grendel Tales Devil May Care 02.cbr',[],p,member_path='Grendel Tales Devil May Care 01-02/Grendel Tales Devil May Care 02.cbr')['number']=='2'
assert not bundle_import.target_for({},'Grendel Tales Devil May Care 02.cbr',[],{**p,'publisher':'Other'})
assert not bundle_import.target_for({},'Grendel Tales Devil May Care 02.cbr',[],{**p,'issue_totals':{'1':6,'2':6}})
p=r21_plan('The Dirty Pair: Sim Hell','Dark Horse',1993,1993,{'1':'1993','2':'1993'})
assert bundle_import.target_for({},'Sim Hell 01.cbr',[],p,member_path='Sim Hell 01-02/Sim Hell 01.cbr')['number']=='1'
assert not bundle_import.target_for({},'Sim Hell 01.cbr',[],{**p,'publisher':'Other'})
assert not bundle_import.target_for({'issue_number':'2'},'Sim Hell 01.cbr',[],p)
p=r21_plan('Red Agent','Zenescope Entertainment',2016,2016,{'1':'2016','2':'2016'})
assert bundle_import.target_for({},'Grimm Fairy Tales Presents Red Agent 001(2016)(Digital)(Scanner).cbr',[],p)['number']=='1'
assert not bundle_import.target_for({},'Grimm Fairy Tales Presents Red Agent 001(2017)(Digital)(Scanner).cbr',[],p)
assert not bundle_import.target_for({},'Grimm Fairy Tales Presents Red Agent 001(2016)(Digital)(Scanner).cbr',[],{**p,'publisher':'Other'})
print('PASS: exact catalog-scoped alternate series titles, publisher, full volume and dates; wrong dates and publishers rejected.')

p=r21_plan('Fixture Terror','Harvey',1952,1953,{'1':'1952','2':'1953'})
context='Fixture Terror (Harvey) 01-02 (1952-1953)/'
n='Fixture Terror 002 (Harvey 1953) (c2c) [alt scan] (scanner).cbz'
assert bundle_import.target_for({},n,[],p,member_path=context+n)['number']=='2'
assert not bundle_import.target_for({},n.replace('Harvey 1953','Other 1953'),[],p,member_path=context+n)
assert not bundle_import.target_for({},n.replace('1953','1952'),[],p,member_path=context+n)
assert not bundle_import.target_for({},n.replace('[alt scan]','[other edition]'),[],p,member_path=context+n)
assert bundle_import.target_for({},'Fixture Terror 002 (1953) 36pg.cbz',[],p)['number']=='2'
assert not bundle_import.target_for({},'Fixture Terror 002 (1952) 36pg.cbz',[],p)
print('PASS: exact publisher-qualified complete parent, alt scan marker and 36pg; conflicting labels remain held.')

p=r21_plan('AloneNotLonely','Markosia Publishing',2021,2025,{'1':None,'2':None,'3':None,'4':None},source_only=True,source_verified=True,source_page='https://example.invalid/verified')
for n,no in [('AloneNotLonely (2021) (Digital).cbr','1'),('AloneNotLonely2 - Leviathan (2022) (Digital).cbr','2'),('AloneNotLonely3 - The Oneironaut (2025) (Digital).cbr','3'),('AloneNotLonely4 - Dream Logic (2025) (Digital).cbr','4')]:
 assert bundle_import.target_for({},n,[],p)['number']==no,n
assert not bundle_import.target_for({},'AloneNotLonely (2022) (Digital).cbr',[],p)
assert not bundle_import.target_for({},'AloneNotLonely2 - Wrong Story (2022).cbr',[],p)
assert not bundle_import.target_for({},'AloneNotLonely (2021) (Digital).cbr',[],{**p,'publisher':'Other'})
print('PASS: independently publisher-listed graphic novel titles map to exact numbered books; unspecified unnumbered editions remain held.')

# Exact reviewed indicia evidence is bound to original bytes and local catalog.
p=r21_plan('Fixture Detective','DC Comics',2005,2005,{'1':'2005','2':'2005','3':'2005'})
with tempfile.TemporaryDirectory() as temp:
 a=pathlib.Path(temp)/'issue.cbz';a.write_bytes(comic(1));other=pathlib.Path(temp)/'other.cbz';other.write_bytes(comic(2))
 n='Fixture Detective #1 (2006).cbz'
 e=server.DB.parent/'verified-bundle-identities.json'
 evidence={'filename':n,'title':'Fixture Detective','number':'1','year':2005,'publisher':'DC Comics','series_id':11,'issue_id':1}
 e.write_text(json.dumps({server.digest_file(a):evidence}))
 try:
  assert server.verified_archive_identity(a,{},n,p)['number']=='1'
  assert not server.verified_archive_identity(other,{},n,p)
  assert not server.verified_archive_identity(a,{'issue_number':'2'},n,p)
  assert not server.verified_archive_identity(a,{'year':'2006'},n,p)
  assert not server.verified_archive_identity(a,{},n,{**p,'publisher':'Other'})
  e.write_text(json.dumps({server.digest_file(a):{**evidence,'issue_id':2}}))
  assert not server.verified_archive_identity(a,{},n,p)
 finally:e.unlink()
print('PASS: exact locally attested archive bytes and printed issue identity must agree with unique local catalog and embedded fields; conflicting evidence rejected.')

# R29: precise date/scan annotations, non-contiguous complete run, and
# numbered translated albums. All tests use synthetic data.
p=r21_plan('Fixture 80-Page Giant','DC Comics',1999,2000,{'1':'1999','2':'2000'})
ctx='Fixture 80-Page Giant 01-02 (1999-2000)/'
for n in ('Fixture 80-Page Giant 02 [2000-06].cbr','Fixture 80-Page Giant 02[2000-06].cbr','Fixture 80-Page Giant 02 (2000) 71p [dc].cbr'):
 assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['number']=='2',n
for n in ('Fixture 80-Page Giant 02 [2000-13].cbr','Fixture 80-Page Giant 02 (1999) 71p [dc].cbr','Fixture 80-Page Giant 02 (2000) 71p [Marvel].cbr'):
 assert not bundle_import.target_for({},n,[],p,member_path=ctx+n),n
p=r21_plan('Fixture DC','DC Comics',1995,1995,{'1':'1995','2':'1995'})
n='Fixture DC 01 (1994) c2c (DC) 20904.cbr';ctx='Fixture DC (DC)(1995)(c) 01-02/'
from unittest.mock import patch
with patch.object(bundle_import,'catalog_issue_year',return_value=True):
 assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['year']=='1995'
 assert not bundle_import.target_for({},n.replace('(DC)','(Marvel)'),[],p,member_path=ctx+n)
 assert not bundle_import.target_for({},n,[],p,member_path='Wrong 01-02 (1995)/'+n)
with patch.object(bundle_import,'catalog_issue_year',return_value=False):
 assert not bundle_import.target_for({},n,[],p,member_path=ctx+n)
p=r21_plan('Fixture Noncontinuous','Charlton',1967,1968,{'1':'1967','2':'1967','3':'1968','19':'1967'})
n='Fixture Noncontinuous 003 c2c Charlton Jan 1968 titanfan.cbz'
assert bundle_import.target_for({},n,[],p,member_path='Fixture Noncontinuous 01-03 + 19 (1967)/'+n)['number']=='3'
assert not bundle_import.target_for({},n,[],p,member_path='Fixture Noncontinuous 01-03 + 20 (1967)/'+n)
p=r21_plan('Fixture Harrier','Harrier',1984,1985,{'1':'1984','2':'1985'})
n='Fixture Harrier 002 (1985-02-harrier) 33p (benedict) [harrier].cbr'
assert bundle_import.target_for({},n,[],p,member_path='Fixture Harrier 001-002 (1984-1985)/'+n)['number']=='2'
assert not bundle_import.target_for({},n.replace('[harrier]','[DC]'),[],p,member_path='Fixture Harrier 001-002 (1984-1985)/'+n)
print('PASS: bounded scan IDs, year-month dates, exact publisher tags, numeric titles, and noncontiguous full catalog parent; conflicting labels rejected.')
p=r21_plan('Fixture Tome','Delcourt',2018,2019,{'1':None,'2':None},source_only=True,source_verified=True,source_page='https://example.invalid/verified')
a='Fixture Tome T1 - First Story (2018).cbr';b='Fixture Tome T2 - Last Story (scanlation).cbr';ctx='Fixture Tome (T1-T2)/'
assert bundle_import.target_for({},a,[],p,member_path=ctx+a)['year']=='2018'
assert bundle_import.target_for({},b,[],p,member_path=ctx+b)['year']==''
assert not bundle_import.target_for({},b,[],p,member_path='Other Tome (T1-T2)/'+b)
assert not bundle_import.target_for({},a.replace('(2018)','(2017)'),[],p,member_path=ctx+a)
assert not bundle_import.target_for({'issue_number':'1'},b,[],p,member_path=ctx+b)
print('PASS: exact numbered translated tomes, full source parent and known dates; undated scan remains undated, conflicting identity rejected.')

from unittest.mock import MagicMock
p=r21_plan('Fixture Split','Marvel',1989,1994,{'1':'1989','2':'1994'},totals=1,issue_segments={'1':'gcd:101','2':'gcd:102'},issue_targets={'1':{'publisher':'Marvel','series':'Fixture Split (1989)'},'2':{'publisher':'Marvel','series':'Fixture Split (1994)'}})
n='Fixture Split v2 02 (of 02) (1989) (Digital) (Scanner).cbz';ctx='Fixture Split v2 01-02 (1989)/'
m={'series':'Fixture Split','issue_number':'2','year':'1994','publisher':'Marvel','volume':'2'}
con=MagicMock()
row={'name':'Fixture Split','publisher':'Marvel','year':1994,'number':'2 (1)','key_date':'1994-02-00'}
con.__enter__.return_value.execute.return_value.fetchall.return_value=[row]
with patch.object(gcd_local,'conn',return_value=con):
 assert bundle_import.target_for(m,n,[],p,member_path=ctx+n)['series']=='Fixture Split (1994)'
 for bad in ({**m,'year':'1993'},{**m,'volume':'3'},{**m,'publisher':'DC Comics'},{**m,'issue_number':'1'}):
  assert not bundle_import.target_for(bad,n,[],p,member_path=ctx+n)
 assert not bundle_import.target_for(m,n,[],p,member_path='Other Split v2 01-02 (1989)/'+n)
 con.__enter__.return_value.execute.return_value.fetchall.return_value=[]
 assert not bundle_import.target_for(m,n,[],p,member_path=ctx+n)
print('PASS: cross-volume filename start year requires precise later catalog segment, matching embedded metadata and full numbered volume context.')
# Revision 30: complete integer listing includes a separately cataloged half issue.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(30001,'Fixture Fractional Run','Image','image','fixturefractionalrun',2000,0,0,4)")
 for i,n,y in [(1,'1','2000'),(2,'2','2001'),(3,'2.5','2001'),(4,'3','2002')]:
  c.execute("INSERT INTO issue VALUES(?,30001,?,?,'',0,'')",(300010+i,n,y+'-01-00'))
item30={'title':'Fixture Fractional Run #1 – 3 (2000)','kind':'bundle','year':2000,'number':'','page':'https://getcomics.org/other-comics/fixture-fractional-run/','tags':['Image'],'listed':int(time.time()),'publisher':'Image'}
plan30=server.bundle_plan(item30)
assert plan30 and plan30['spec']['end_year']==2002 and plan30['spec']['issue_years']['3']=='2002',plan30
old30=r21_plan('Fixture Fractional Run','Image',2000,2000,{'1':None,'2':None,'3':None},source_only=True,source_verified=True,source_page=item30['page'])
old30['issue_targets']={n:{'publisher':'Image','series':'Fixture Fractional Run (2000)'} for n in old30['numbers']}
records30={item30['page']:{'run':old30,'publisher':'Image','series':'Fixture Fractional Run (2000)'}}
enriched30=server.source_bundle_fallback(item30,plan30,{},records30)['spec']
assert enriched30['catalog_enriched'] and enriched30['issue_targets']==old30['issue_targets'] and enriched30['end_year']==2002
n='Fixture Fractional Run 002.5 (2001) (Digital).cbz'
assert server.catalog_fractional_bonus({},n,enriched30)['number']=='2.5'
assert not server.catalog_fractional_bonus({},n.replace('002.5','003.5'),enriched30)
assert not server.catalog_fractional_bonus({'publisher':'Marvel'},n,enriched30)
assert not server.catalog_fractional_bonus({},n.replace('2001','2002'),enriched30)
partial30=server.bundle_plan({**item30,'title':'Fixture Fractional Run #1 – 2 (2000)'});assert not server.bundle_metadata_ready(partial30)
print('PASS: exact complete numbered pack expands dates despite a cataloged fractional bonus, upgrades saved source record without changing its route, and rejects unrelated fractional labels.')

p=r21_plan('Marineman','Image',2010,2011,{'1':'2010','2':'2011'})
n="Ian Churchill's Marineman 02 [Image] (2011) (Minutemen-DTs).cbz"
ctx="Ian Churchill's Marineman 01-02 (2010-2011)/"
assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['number']=='2'
assert not bundle_import.target_for({},n.replace('2011','2010'),[],p,member_path=ctx+n)
assert not bundle_import.target_for({},n,[],{**p,'publisher':'Marvel'},member_path=ctx+n)
assert not bundle_import.target_for({},n,[],{**p,'issue_totals':{'1':6,'2':6}},member_path=ctx+n)
p=r21_plan('The Bleiberg Project','Europe Comics',2017,2019,{'1':'2017','2':'2017','3':'2019'})
ctx='The Bleiberg Project 01-03 (2017-2019)/'
for n,num in [('The Bleiberg Project 01 Ghosts of the Past (2017) (Digital) (Europe Comics).cbr','1'),('The Bleiberg Project 02 Deep Zone (Digital) (Europe Comics).cbr','2')]:
 assert bundle_import.target_for({},n,[],p,member_path=ctx+n)['number']==num
 assert not bundle_import.target_for({},n,[],p,member_path='Wrong Parent/'+n)
 assert not bundle_import.target_for({},n.replace('Europe Comics','Other'),[],p,member_path=ctx+n)
assert not bundle_import.target_for({},'The Bleiberg Project 02 Other Story (Digital) (Europe Comics).cbr',[],p,member_path=ctx+'The Bleiberg Project 02 Other Story (Digital) (Europe Comics).cbr')
print('PASS: exact creator-branded alias and publisher-listed album subtitles; wrong titles, publishers, publication dates and incomplete catalog runs rejected.')

with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(30002,'The Red Star: Sword of Lies','Archangel Studios','archangelstudios','theredstarswordoflies',2006,0,0,3)")
 for i in range(1,4):c.execute("INSERT INTO issue VALUES(?,30002,?,'','',0,'')",(300020+i,str(i)))
p=r21_plan('The Red Star: Sword of Lies','Crossgen',2006,2008,{'1':'2006','2':'2007','3':'2008'})
value={'id':20508,'title':'The Red Star: Sword of Lies','publisher':'Crossgen','start_year':2006,'count':3}
spec={**p,'issue_segments':{n:20508 for n in p['numbers']}}
plan={'spec':spec,'value':value,'segments':[{'value':value,'numbers':p['numbers']}],'folder':None}
corrected=server.corrected_original_bundle_catalog(plan)
assert corrected['value']['publisher']=='Archangel Studios' and corrected['spec']['corrected_original_publisher']
assert server.corrected_original_bundle_catalog({**plan,'value':{**value,'publisher':'Other'}})['value']['publisher']=='Other'
run={**corrected['spec'],'publisher':'Archangel Studios','series':'The Red Star - Sword of Lies (2006)','issue_targets':{n:{'publisher':'Archangel Studios','series':'The Red Star - Sword of Lies (2006)'} for n in p['numbers']}}
m={'series':'The Red Star: Sword of Lies','publisher':'Marvel','volume':'2006','issue_number':'1','year':'2006'}
n='The Red Star - Sword of Lies 001 (2006) (Digital-HD).cbz'
assert bundle_import.target_for(m,n,[],run)['publisher']=='Archangel Studios'
for bad in ({**m,'year':'2007'},{**m,'publisher':'Other'},{**m,'volume':'2007'},{**m,'issue_number':'2'}):
 assert not bundle_import.target_for(bad,n,[],run)
assert not bundle_import.verified_original_publisher(m,'Crossgen',run['series'],'1','2006')
print('PASS: known printed-original publisher correction requires exact complete GCD catalog and matching volume/issue/date; contradictory labels rejected.')

# A confirmed original digital edition and explicit volume-year/month scans.
# These are synthetic metadata records only; no external comic content.
from unittest.mock import patch
import comicvine as cv
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(213953,'Freakier Than Normal','Antarctic Press','antarcticpress','freakierthannormal',2024,0,1,7)")
 c.execute("INSERT INTO issue VALUES(2650583,213953,'4','2024-08-07','2024-08-07',0,'')")
freak={'title':'Freakier Than Normal','canonical_title':'Freakier Than Normal','series':'Freakier Than Normal (2024)','publisher':'Antarctic Press','numbers':[str(i) for i in range(1,8)],'year':2024,'end_year':2026,'issue_year_options':{'4':['2024']},'issue_years':{'4':'2024'},'issue_segments':{str(i):'gcd:213953' for i in range(1,8)},'issue_totals':{str(i):7 for i in range(1,8)}}
m={'series':'Freakier Than Normal : Frame Trap','publisher':'Alpha Eve','year':'2023','month':'2'}
f='Freakier Than Normal 004 (2023) (digital) (Fixture).cbz'; parent='Freakier Than Normal 001-007 (2024-2026)/'
t=bundle_import.target_for(m,f,[],freak,parent+f)
assert t and t['number']=='4' and t['year']=='2024' and bundle_import.verified_original_publisher(m,t['publisher'],t['series'],t['number'],t['year']),t
for wrong in [{**m,'publisher':'Other'},{**m,'series':'Freakier Than Normal : Other Story'},{**m,'year':'2022'},{**m,'issue_number':'5'}]:
 assert bundle_import.target_for(wrong,f,[],freak,parent+f) is None,wrong
assert bundle_import.target_for(m,f.replace('004','005'),[],freak,parent+f.replace('004','005')) is None
assert bundle_import.target_for(m,f,[],freak,'Other 001-007 (2024-2026)/'+f) is None
gold={'title':'Fixture Summer Special','canonical_title':'Fixture Summer Special','publisher':'Fixture Press','series':'Fixture Summer Special (2007)','numbers':['1','2','3','4'],'year':2007,'end_year':2008,'issue_year_options':{'3':['2008'],'4':['2008']},'issue_years':{'3':'2008','4':'2008'},'issue_segments':{str(i):9001 for i in range(1,5)},'issue_totals':{str(i):4 for i in range(1,5)}}
entries=[{'volume':{'id':9001,'name':'Fixture Summer Special'},'issue_number':'3','cover_date':'2008-04-01'},{'volume':{'id':9001,'name':'Fixture Summer Special'},'issue_number':'4','cover_date':'2008-11-01'}]
with patch.object(cv,'cache_get',side_effect=lambda kind,key:entries if (kind,key)==('series-issues','9001') else None):
 for issue,month,mi in [(3,'April','4'),(4,'November','11')]:
  f=f'Fixture Summer Special Vol.2007 #{issue:02d} ({month}, 2008).cbz';parent='Fixture Summer Special 001-004 (2007-2008)/'
  m={'series':'Fixture Summer Special','issue_number':str(issue),'volume':'2007','publisher':'Fixture Press','year':'2008','month':mi}
  t=bundle_import.target_for(m,f,[],gold,parent+f);assert t and t['number']==str(issue) and t['year']=='2008',t
  for wrong in [{**m,'month':'1'},{**m,'publisher':'Other'},{**m,'volume':'2008'},{**m,'issue_number':'5'}]:
   assert bundle_import.target_for(wrong,f,[],gold,parent+f) is None,wrong
  assert bundle_import.target_for(m,f.replace(month,'January'),[],gold,parent+f) is None
  assert bundle_import.target_for(m,f.replace('Vol.2007','Vol.2008'),[],gold,parent+f) is None
print('PASS: independently confirmed alternate edition, volume/date format and conflicting metadata rejection.')

# A fully cataloged joint-publisher run and independently numbered parts.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(47001,'Fixture Crossover','DC; Dark Horse','dcdarkhorse','fixturecrossover',1994,0,0,4)")
 for n,cover,sale in [(1,'1994-12-00','1994-10-13'),(2,'1995-01-00','1994-11-17'),(3,'1995-02-00','1994-12-15'),(4,'1995-03-00','1995-01-19')]:
  c.execute("INSERT INTO issue VALUES(?,47001,?,?,?,0,'')",(470010+n,str(n),cover,sale))
joint={'title':'Fixture Crossover','canonical_title':'Fixture Crossover','series':'Fixture Crossover (1994)','publisher':'DC; Dark Horse','year':1994,'end_year':1995,'numbers':['1','2','3','4'],'issue_segments':{str(n):'gcd:47001' for n in range(1,5)},'issue_totals':{str(n):4 for n in range(1,5)},'issue_years':{'1':'1994','2':'1994','3':'1994','4':'1995'},'issue_year_options':{'1':['1994'],'2':['1994','1995'],'3':['1994','1995'],'4':['1995']}}
for n in range(1,4):
 name=f'Fixture Crossover {n:03d} (1994).cbz';member='Fixture Crossover 001-004 (1994)/'+name
 m={'series':'Fixture Crossover','publisher':'DC Comics','issue_number':str(n),'issue_title':f'Part {n} of 4','year':'1993' if n==1 else '1994','month':'12' if n==1 else '1'}
 t=bundle_import.target_for(m,name,[],joint,member)
 assert t and t['number']==str(n) and bundle_import.verified_original_publisher(m,t['publisher'],t['series'],t['number'],t['year']),t
 for bad in ({**m,'publisher':'Other'},{**m,'issue_number':'9'},{**m,'year':'1990'},{**m,'issue_title':'Part 9 of 4'}):
  assert not bundle_import.target_for(bad,name,[],joint,member),bad
 if n==1:assert not bundle_import.target_for({**m,'month':'11'},name,[],joint,member)
print('PASS: joint publisher, full numbered parts, independently cataloged dates, contradictory metadata rejected.')

# Independently reviewed bonus archive must not fill a missing expected issue.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(47002,'Fixture Graphic Novel','Marvel','marvel','fixturegraphicnovel',1982,0,0,11)")
 c.execute("INSERT INTO issue VALUES(470021,47002,'11','1984-10-00','1984-06-28',0,'Fixture Mini')")
bonus_run={'title':'Fixture Mini','canonical_title':'Fixture Mini','series':'Fixture Mini (1984)','publisher':'Marvel','year':1984,'end_year':1985,'numbers':['1','2'],'issue_segments':{'1':'gcd:47003','2':'gcd:47003'},'issue_totals':{'1':2,'2':2},'issue_years':{'1':'1984','2':'1985'},'issue_year_options':{'1':['1984'],'2':['1985']}}
bonus_name='Fixture Mini (1984).cbz'
img=io.BytesIO();Image.new('RGB',(80,120),'blue').save(img,'JPEG')
raw=io.BytesIO()
with zipfile.ZipFile(raw,'w') as z:z.writestr('page.jpg',img.getvalue())
payload=raw.getvalue();digest=hashlib.sha256(payload).hexdigest()
proof={'filename':bonus_name,'title':'Fixture Graphic Novel','publisher':'Marvel','parent_title':'Fixture Mini','parent_series_id':47003,'series_id':47002,'issue_id':470021,'number':'11','year':'1984'}
evidence=server.DB.parent/'verified-bundle-identities.json'
evidence.write_text(json.dumps({digest:proof}))
staged=downloads.OUT/'verified-bonus-fixture.cbz';staged.write_bytes(payload)
with patch.object(server,'register_new_series',return_value={'publisher':'Marvel','series':'Fixture Graphic Novel (1982)'}):
 t=server.verified_archive_identity(staged,{},bonus_name,bonus_run)
 assert t and t['number']=='11' and t['verified_cross_series_bonus'],t
 assert server.verified_archive_identity(staged,{'issue_number':'1'},bonus_name,bonus_run) is None
 assert server.verified_archive_identity(staged,{},bonus_name,{**bonus_run,'issue_segments':{'1':'gcd:8888'}}) is None
 zdata=io.BytesIO()
 with zipfile.ZipFile(zdata,'w') as z:
  z.writestr(bonus_name,payload)
  z.writestr('Fixture Mini 02 (1985).cbz',payload)
 zdata.seek(0);seen=[]
 with zipfile.ZipFile(zdata) as z:
  result=bundle_import.import_zip(z,downloads.OUT,server.db,lambda *a:{},lambda p,t:seen.append(t['number']),lambda p:None,preferred=bonus_run,identity_resolver=server.verified_archive_identity)
 assert set(seen)=={'2','11'} and result.get('missing_expected')==['1'],(result,seen)
 staged.write_bytes(payload+b'changed')
 assert server.verified_archive_identity(staged,{},bonus_name,bonus_run) is None
staged.unlink();evidence.unlink()
print('PASS: hash-bound cross-series bonus routed independently; missing advertised issue remains missing.')

# A printed indicia may prove a catalog gap or inaccurate date, but only
# local reviewed digest evidence with exact catalog segment and snapshot.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(47004,'Fixture Printed Date','Image','image','fixtureprinteddate',2005,0,0,2)")
 c.execute("INSERT INTO issue VALUES(470041,47004,'1','','',0,'')")
 c.execute("INSERT INTO issue VALUES(470042,47004,'2','2005-09-00','',0,'')")
run={'title':'Fixture Printed Date','canonical_title':'Fixture Printed Date','series':'Fixture Printed Date (2005)','publisher':'Image','numbers':['1','2'],'year':2005,'end_year':2006,'source_verified':True,'source_page':'https://getcomics.org/other-comics/fixture-printed-date/','source_only':False,'issue_segments':{'1':'gcd:47004','2':'gcd:47004'},'issue_totals':{'1':2,'2':2},'issue_year_options':{'1':[],'2':['2005']},'issue_years':{'2':'2005'}}
name='Fixture Printed Date 01 [2005] (Fixture-DCP).cbz'
parent='Fixture Printed Date 01-02 (2005-2006)/'
assert bundle_import.target_for({},name,[],run,parent+name)['number']=='1'
assert not bundle_import.target_for({},name.replace('01 [2005]','02 [2006]'),[],run,parent+name.replace('01 [2005]','02 [2006]'))
assert not bundle_import.target_for({'issue_number':'2'},name,[],run,parent+name)
assert not bundle_import.target_for({},name,[],{**run,'source_verified':False},parent+name)
evidence=server.DB.parent/'verified-bundle-identities.json'
p=downloads.OUT/'printed-date-fixture.cbz';p.write_bytes(comic(1));digest=hashlib.sha256(p.read_bytes()).hexdigest()
for num,year,date,prior,issue in [('1','2005','2005-08','',470041),('2','2006','2006-04','2005-09-00',470042)]:
 f=f'Fixture Printed Date {num} ({year}).cbz'
 proof={'filename':f,'title':'Fixture Printed Date','publisher':'Image','series_id':47004,'issue_id':issue,'number':num,'year':year,'printed_date':date,'catalog_key_date':prior,'catalog_on_sale_date':''}
 evidence.write_text(json.dumps({digest:proof}))
 t=server.verified_archive_identity(p,{},f,run)
 assert t and t['number']==num and t['year']==year,t
 assert not server.verified_archive_identity(p,{'month':'12'},f,run)
 assert not server.verified_archive_identity(p,{},f,{**run,'end_year':2004})
 assert not server.verified_archive_identity(p,{},f,{**run,'issue_segments':{num:'gcd:999'}})
 evidence.write_text(json.dumps({digest:{**proof,'catalog_key_date':'1990-01-00'}}))
 assert not server.verified_archive_identity(p,{},f,run)
p.unlink();evidence.unlink()
print('PASS: complete-run bracketed dates and digest-bound printed date corrections for missing or erroneous catalog dates.')

# Vintage ordinal and imprint tags and undated publisher/page-count scans
# require exact complete catalog identity and matching parent range.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(200001,'Fixture Vintage','Marvel','marvel','fixturevintage',1949,0,0,2)")
 c.execute("INSERT INTO series VALUES(200002,'Fixture Vintage','Marvel','marvel','fixturevintage',1953,0,0,2)")
 for sid,yr in [(200001,1949),(200002,1953)]:
  for n in (1,2):c.execute("INSERT INTO issue VALUES(?,?,?,?,'',0,'')",(sid*10+n,sid,str(n),f'{yr}-10-00'))
 c.execute("INSERT INTO series VALUES(200003,'Fixture Color','Malibu','malibu','fixturecolor',1991,0,0,2)")
 for n in (1,2):c.execute("INSERT INTO issue VALUES(?,200003,?,'1991-10-00','',0,'')",(2000030+n,str(n)))
def legacy_run(title,year,pub,id):
 return {'title':title,'canonical_title':title,'series':f'{title} ({year})','publisher':pub,'year':year,'end_year':year,'numbers':['1','2'],'issue_year_options':{'1':[str(year)],'2':[str(year)]},'issue_years':{'1':str(year),'2':str(year)},'issue_segments':{'1':f'gcd:{id}','2':f'gcd:{id}'},'issue_totals':{'1':2,'2':2}}
pv=legacy_run('Fixture Vintage',1953,'Marvel',200002)
n='Fixture Vintage (2nd series) 001 (Atlas.1953) (c2c).cbz';parent='Fixture Vintage (2nd series) 001-002 (Atlas 1953)/'
assert bundle_import.target_for({},n,[],pv,parent+n)
assert not bundle_import.target_for({},n.replace('2nd','1st'),[],pv,parent.replace('2nd','1st')+n)
assert not bundle_import.target_for({},n.replace('1953','1954'),[],pv,parent+n)
assert not bundle_import.target_for({'publisher':'DC Comics'},n,[],pv,parent+n)
pc=legacy_run('Fixture Color',1991,'Malibu',200003)
n='Fixture Color 001 Malibu (27 pgs).cbr';parent='Fixture Color 001-002 Malibu/'
assert bundle_import.target_for({},n,[],pc,parent+n)
assert not bundle_import.target_for({},n,[],pc,'Fixture Color 001-003 Malibu/'+n)
assert not bundle_import.target_for({},n.replace('Malibu','Marvel'),[],pc,parent+n)
assert not bundle_import.target_for({},n,[],{**pc,'source_only':True},parent+n)
print('PASS legacy ordinal/imprint and page count scans; wrong range, publisher, year and ordinal rejected.')
# Explicit first-volume pack with final cover year, not arbitrary date shifting.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(200004,'Fixture Volume','DC','dccomics','fixturevolume',1990,0,0,2)")
 c.execute("INSERT INTO issue VALUES(2000041,200004,'1','1990-11-00','1990-10-01',0,'')")
 c.execute("INSERT INTO issue VALUES(2000042,200004,'2','1991-01-00','1990-11-01',0,'')")
 c.execute("INSERT INTO series VALUES(200005,'Fixture Volume Christmas Special','DC','dccomics','fixturevolumechristmasspecial',1991,0,0,1)")
 c.execute("INSERT INTO issue VALUES(2000051,200005,'1','1992-02-00','1991-12-01',0,'')")
 c.execute('ALTER TABLE issue ADD COLUMN volume TEXT')
 c.execute("UPDATE issue SET volume='1' WHERE series_id=200004")
vitem={'title':'Fixture Volume Vol. 1 #1 – 2 (1991)','year':1991,'kind':'bundle','publisher':'DC Comics','page':'https://getcomics.org/dc/fixture-volume-1-2-1991/'}
vplan=server.previous_year_numbered_volume(vitem)
assert vplan and vplan['value']['gcd_id']==200004 and vplan['spec']['year']==1990
assert not server.previous_year_numbered_volume({**vitem,'title':'Fixture Volume #1 – 2 (1991)'})
assert not server.previous_year_numbered_volume({**vitem,'title':'Fixture Volume Vol. 1 #1 – 3 (1991)'})
pr={**vplan['spec'],'publisher':'DC Comics','series':'Fixture Volume (1990)'}
special={'series':'Fixture Volume Christmas Special','issue_number':'1','year':'1991','publisher':'DC Comics'}
assert server.catalog_special_bonus(special,'Fixture Volume Christmas Special (1992).cbr',pr)[0]['id']==200005
assert not server.catalog_special_bonus({**special,'publisher':'Marvel'},'Fixture Volume Christmas Special (1992).cbr',pr)
assert not server.catalog_special_bonus({**special,'year':'1990'},'Fixture Volume Christmas Special (1992).cbr',pr)
print('PASS exact previous-year complete first volume and independent special; contradictory dates and publishers rejected.')
# Partial ongoing volume starts earlier than the listing's issue release year.
with sqlite3.connect(gcd_local.INDEX) as c:
 c.execute("INSERT INTO series VALUES(200006,'Fixture Ongoing','DC','dccomics','fixtureongoing',2023,0,1,4)")
 for n in range(1,5):
  year=2023 if n<3 else 2025
  c.execute("INSERT INTO issue(id,series_id,number,key_date,on_sale_date,on_sale_uncertain,title) VALUES(?,?,?,?,?,0,'')",(2000060+n,200006,str(n),f'{year}-08-01',f'{year}-07-01'))
partial={'title':'Fixture Ongoing #3 – 4 (2025)','year':2025,'kind':'bundle','publisher':'DC Comics','page':'https://getcomics.org/dc/fixture-ongoing-3-4-2025/'}
plan=server.bundle_plan(partial)
assert plan and plan['value']['gcd_id']==200006 and plan['value']['start_year']==2023 and server.bundle_metadata_ready(plan)
assert not server.bundle_plan({**partial,'title':'Fixture Ongoing #2 – 4 (2025)'})
cvv={'id':200007,'name':'Fixture Digital','start_year':'2023','publisher':{'name':'Marvel'},'count_of_issues':4}
i={'title':'Fixture Digital #3 – 4 (2025)','year':2025,'kind':'bundle','publisher':'Marvel','page':'https://getcomics.org/marvel/fixture-digital-3-4-2025/'}
cvissues=[{'id':30,'issue_number':'3','volume':{'id':200007},'cover_date':'2025-08-01'},{'id':40,'issue_number':'4','volume':{'id':200007}}]
oldsearch=server.comicvine.volume_search;oldget=server.comicvine.cache_get
server.comicvine.volume_search=lambda title,pub=None,cached_only=False: [cvv] if server.comicvine.title_key(title)==server.comicvine.title_key(cvv['name']) else []
server.comicvine.cache_get=lambda kind,key:cvissues if kind=='series-issues' and key=='200007' else oldget(kind,key)
try:
 spec=source_releases.bundle_range(i)
 p=server.cached_cv_bundle_catalog(spec,'Marvel'); assert p and p[0]['catalog_number_verified'] and p[0]['issue_year_options']['4']==[]
 assert not server.cached_cv_bundle_catalog(spec,'DC Comics')
 cvissues[1]['cover_date']='2024-01-01'
 assert not server.cached_cv_bundle_catalog(spec,'Marvel')
 cvissues[1].pop('cover_date');cvissues[0].pop('cover_date')
 assert not server.cached_cv_bundle_catalog(spec,'Marvel')
finally:
 server.comicvine.volume_search=oldsearch;server.comicvine.cache_get=oldget
print('PASS partial catalog release date versus volume start; missing dates require known numbered identity, conflicting dates rejected.')
# Numeric Comic Vine volume ID and exact numbered story arc distinguish a
# series-start year scan label from a later issue's verified release year.
pref={'title':'Fixture Digital','canonical_title':'Fixture Digital','series':'Fixture Digital (2023)','publisher':'Marvel','year':2026,'end_year':2026,'numbers':['22','23'],'issue_year_options':{'22':['2026'],'23':['2026']},'issue_years':{'22':'2026','23':'2026'},'issue_segments':{'22':200008,'23':200008},'issue_totals':{'22':24,'23':24},'catalog_number_verified':True}
meta={'series':'Fixture Digital','issue_number':'23','volume':'200008','year':'2023','publisher':'Marvel','issue_title':'Fixture Story Part 5: Alternate subtitle'}
issues=[{'id':230,'issue_number':'23','volume':{'id':200008,'name':'Fixture Digital'},'name':'Fixture Story Part 5: Catalog subtitle','cover_date':'2026-04-19','store_date':'2026-04-10'}]
oldget=server.comicvine.cache_get
server.comicvine.cache_get=lambda kind,key:issues if kind=='series-issues' and key=='200008' else oldget(kind,key)
name='Fixture Digital 023 (2023) (digital).cbz'
try:
 result=bundle_import.target_for(meta,name,[],pref);assert result and result['year']=='2026',result
 for bad in ({'volume':'200009'},{'publisher':'DC Comics'},{'issue_number':'22'},{'year':'2024'},{'month':'4'},{'issue_title':'Fixture Story Part 4: Alternate subtitle'},{'issue_title':'Unrelated Part 5: Alternate subtitle'}):
  assert not bundle_import.target_for({**meta,**bad},name,[],pref),bad
 assert not bundle_import.target_for(meta,name.replace('023','022'),[],pref)
 assert not bundle_import.target_for(meta,name,[],{**pref,'source_only':True})
 issues[0]['store_date']='2025-04-10'
 assert not bundle_import.target_for(meta,name,[],pref)
finally:server.comicvine.cache_get=oldget
print('PASS exact numeric CV volume and numbered arc correct mislabeled volume-start year; conflicts held.')
