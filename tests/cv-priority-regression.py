import json, sqlite3, time, threading, tempfile, pathlib, urllib.request, urllib.error
import comicvine as cv, server, new_series, setup_auth
from unittest.mock import patch
from http.server import ThreadingHTTPServer
assert server.ROOT.name.startswith('synthetic')
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
cv.KEY.write_text('x'*40)
cv.MIN_REQUEST_INTERVAL=0
now=int(time.time())
class Response:
 def __enter__(self):return self
 def __exit__(self,*a):pass
 def read(self,*a):return b'{"status_code":1,"results":[]}'
calls=[]
def fake_open(*a,**kw):calls.append(1);return Response()
def seed(n):
 with cv.connection() as c:
  c.execute('DELETE FROM calls');c.executemany('INSERT INTO calls VALUES (?)',[(now-100,)]*n)
with patch.object(cv.OPENER,'open',fake_open):
 seed(cv.BACKGROUND_LIMIT-1)
 with cv.background_requests():
  cv.request('search',{})
  try:cv.request('issues',{});raise AssertionError('background exceeded reserve')
  except cv.Temporary as e:assert 'budget' in str(e)
 assert len(calls)==1
 assert cv.request_limit()==cv.HOUR_LIMIT
 cv.request('search',{})
 assert len(calls)==2
 seed(cv.HOUR_LIMIT)
 try:cv.request('search',{});raise AssertionError('total limit exceeded')
 except cv.Temporary:pass
 assert len(calls)==2
 assert server.cv_retry_at(cv.HOUR_LIMIT)>now
 # Existing true provider pause must block foreground too, even with free allowance.
 seed(0);cv.cache_put('provider','pause',True,60)
 try:cv.request('search',{});raise AssertionError('provider pause bypassed')
 except cv.Temporary:pass
 assert len(calls)==2
 with cv.connection() as c:c.execute("DELETE FROM cached WHERE kind='provider' AND key='pause'")
 # Thread-local background context cannot bleed into a manual request.
 with cv.background_requests():
  x=[];t=threading.Thread(target=lambda:x.append(cv.request_limit()));t.start();t.join()
  assert x==[cv.HOUR_LIMIT]
 assert cv.request_limit()==cv.HOUR_LIMIT
 # Actual HTTP refresh accepts and persists a priority request when 180 calls used.
 pub,series='Synthetic','Fixture (2026)'
 v={'id':123456,'title':'Fixture','publisher':pub,'start_year':2026,'count':3,'volume':{'id':123456,'name':'Fixture','publisher':{'name':pub},'start_year':2026,'count_of_issues':3}}
 server.register_new_series(123456,verified=v,followed=False)
 with sqlite3.connect(server.COVERAGE_DB) as c:
  assert c.execute('SELECT priority FROM page_lookup_queue WHERE publisher=? AND series=?',(pub,series)).fetchone()[0]==2
  c.execute('UPDATE page_lookup_queue SET priority=0 WHERE publisher=? AND series=?',(pub,series))
 server.prioritize_recent_metadata()
 with sqlite3.connect(server.COVERAGE_DB) as c:assert c.execute('SELECT priority FROM page_lookup_queue WHERE publisher=? AND series=?',(pub,series)).fetchone()[0]==2
 seed(cv.HOUR_LIMIT)
 with patch.object(setup_auth,'authenticated',lambda _:True):
  http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler);port=http.server_port
  server.HOST='127.0.0.1';server.PORT=port
  t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
  base=f'http://127.0.0.1:{port}'
  try:
   req=urllib.request.Request(base+'/api/series/metadata-refresh',data=json.dumps({'publisher':pub,'series':series}).encode(),headers={'Content-Type':'application/json','Origin':base})
   with urllib.request.urlopen(req,timeout=5) as r:
    assert r.status==202;res=json.load(r);assert res['retry_at']>now
   with sqlite3.connect(server.COVERAGE_DB) as c:
    next_at,priority=c.execute('SELECT next_at,priority FROM page_lookup_queue WHERE publisher=? AND series=?',(pub,series)).fetchone()
    assert priority==3 and next_at==res['retry_at']
  finally:http.shutdown();http.server_close()
print('PASS: background reserve at request boundary; manual capacity; hard cap; real provider pause; thread isolation; new-series priority; saturated HTTP refresh queued.')

# Check All spacing is distinct from Comic Vine pacing. A provider pause
# returned during one lookup stops the queue before the next request.
from contextlib import ExitStack
pending=[{'publisher':'Synthetic','series':'Fixture (2026)','number':str(i),'origin':'lookup'} for i in (1,2)]
sleep=[];lookups=[];states=[];pause=[0]
original_time=time.time
with ExitStack() as stack:
 stack.enter_context(patch.object(new_series,'bulk_pending',lambda:pending))
 stack.enter_context(patch.object(new_series,'bulk_set',lambda *a:states.append(a)))
 stack.enter_context(patch.object(server.downloads,'list_jobs',lambda:[]))
 stack.enter_context(patch.object(server.getcomics,'pause_until',lambda:pause[0]))
 stack.enter_context(patch.object(time,'sleep',lambda v:sleep.append(v)))
 stack.enter_context(patch.object(server,'check_issue_source',lambda *a,**kw:lookups.append(a)))
 assert server._bulk_download_pass() and sleep==[2.5,2.5] and len(lookups)==2
 pause[0]=original_time()+60;lookups.clear();sleep.clear()
 assert not server._bulk_download_pass() and not lookups and not sleep
 pause[0]=0
 def trigger_pause(*a,**kw):
  lookups.append(a);pause[0]=original_time()+60
 with patch.object(server,'check_issue_source',trigger_pause):
  server._bulk_download_pass()
 assert len(lookups)==1 and sleep==[2.5] and states[-1][-1]=='pending'
print('PASS: 2.5-second Check All spacing; provider pause stops further lookups.')

# Stop persists independently of the worker, without deleting prepared counts.
with sqlite3.connect(server.COVERAGE_DB) as c:
 server.library_scan_schema(c)
 c.execute("INSERT OR REPLACE INTO library_scan_run VALUES(1,'comicvine',?,NULL,'running')",(now,))
 c.execute("INSERT OR REPLACE INTO library_scan_items(publisher,series,signature,state,files,identity_checked) VALUES('Synthetic','Fixture (2026)','fixture','catalog',3,1)")
assert server.library_scan_running()
stopped=server.stop_library_scan()
assert stopped['state']=='stopped' and stopped['identity_prepared']==1 and stopped['batch_ready']==1
assert not server.library_scan_running() and server.library_scan_status()['state']=='stopped'
print('PASS: scan stop remains durable and preserves prepared requests.')
