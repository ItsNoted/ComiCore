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
