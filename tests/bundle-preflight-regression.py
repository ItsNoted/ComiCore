import io,sqlite3,json,zipfile,time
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
 assert c.execute('SELECT priority FROM page_lookup_queue WHERE publisher=? AND series=?',newkey).fetchone()==(0,)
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
