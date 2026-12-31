import downloads,server
from unittest.mock import patch
p='https://getcomics.org/dc/fixture-partial-1-3/'
q='https://getcomics.org/dc/fixture-other-1-3/'
x='https://getcomics.org/dc/fixture-held-1-3/'
f='https://getcomics.org/dc/fixture-failed-1-3/'
zero='https://getcomics.org/dc/fixture-empty-1-3/'
def job(page,status='complete',filed=True,counts=None,**kw):
 return {'target':{'kind':'bundle','release_page':page},'status':status,'filed':filed,'bundle_result':{'counts':counts or {}},**kw}
with patch.object(downloads,'JOBS',{'partial':job(p,counts={'imported':2},clear_hidden=True),'duplicate':job(q,counts={'duplicate':3}),'held':job(x,filed=False,counts={'imported':1,'unmatched':1}),'failed':job(f,status='failed',filed=False,counts={'imported':1}),'empty':job(zero,counts={'ignored':1})}):
 assert downloads.processed_bundle_pages()==sorted([downloads.bundle_key(p),downloads.bundle_key(q)])
 assert downloads.bundle_is_processed(p.rstrip('/'))
 for page in (x,f,zero,'https://getcomics.org/dc/fixture-partial-1-4/'):assert not downloads.bundle_is_processed(page)
 with patch.object(server.source_releases,'recent_bundle_items',side_effect=AssertionError('must reject before source lookup')):
  for page in (p,q):
   try:server.queue_selected_release(page);raise AssertionError('duplicate source queued')
   except ValueError as e:assert 'already been processed' in str(e)
   try:downloads.enqueue('https://example.org/files/fixture.zip','fixture.zip',target={'kind':'bundle','release_page':page});raise AssertionError('duplicate source enqueued')
   except ValueError as e:assert 'already been processed' in str(e)
 # Poll response includes the processed page despite hidden history.
 with patch.object(server,'download_status',return_value=[]):
  data=server.discover_transfer_status()
  assert downloads.bundle_key(p) in data['processed_bundle_pages'] and downloads.bundle_key(p) in data['dismissed_bundle_pages']
 print('PASS: incomplete successful archive and duplicate-only archive hidden by exact page, not by series; hidden history remains effective, held/failed/empty archives remain eligible; queue guard precedes network lookup.')
