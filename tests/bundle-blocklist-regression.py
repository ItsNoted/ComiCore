"""No network or real files: exercise persistent exact-listing blocklist."""
import json,time,threading,urllib.request,urllib.error,http.cookiejar
from unittest.mock import patch
import server,downloads,source_releases
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
def page(slug):return 'https://getcomics.org/other-comics/'+slug+'/'
def job(id,slug,error,status='failed',kind='bundle',when=1):
 return {'id':id,'filename':slug+'.zip','created':when,'finished':when+1,'status':status,'filed':False,'received':0,'total':None,'error':error,'target':{'kind':kind,'release_page':page(slug)}}
with downloads.LOCK:
 downloads.JOBS.update({
 'dead':job('dead','dead','Download source returned HTTP 404'),
 'gone':job('gone','gone','Download source returned HTTP 410'),
 'deny1':job('deny1','denied','Download source returned HTTP 403'),
 'rate1':job('rate1','rate','Download source returned HTTP 429'),
 'rate2':job('rate2','rate','Download source returned HTTP 429',when=2),
 'temp1':job('temp1','temporary','Download source returned HTTP 503'),
 'temp2':job('temp2','temporary','Download failed; check the direct link',when=2),
 'held':job('held','held','No unique series match','complete'),
 'cancelled':job('cancelled','cancelled','Download source returned HTTP 404','cancelled'),
 'single':job('single','single','Download source returned HTTP 404',kind='issue'),
 'space':job('space','space','Not enough staging space'),
 'html':job('html','html','Link is a web page, not a direct comic file'),
 'old':job('old','recovered','Download source returned HTTP 403'),
 'success':job('success','recovered',None,'complete',when=2),
 'new':job('new','recovered','Download source returned HTTP 403',when=3),
 })
 assert set(downloads.refresh_bundle_blocks())=={page(x).rstrip('/') for x in ('dead','gone','html')}
 assert not downloads.bundle_is_blocked(page('denied'))
 downloads.JOBS['deny2']=job('deny2','denied','Download source returned HTTP 403',when=2)
 assert downloads.bundle_is_blocked(page('denied')) is False
 downloads.refresh_bundle_blocks()
 assert downloads.bundle_is_blocked(page('denied')) and downloads.bundle_is_blocked(page('denied').rstrip('/'))
 assert downloads.public(downloads.JOBS['deny2'])['blocklisted'] is True
 assert not downloads.public(downloads.JOBS['rate1']).get('blocklisted')
 assert not downloads.bundle_is_blocked(page('denied')+'?x=1')
 assert set(json.loads(downloads.BUNDLE_BLOCKLIST.read_text()))==set(downloads.blocked_bundle_pages())
 # Clear failed history cannot change blocklist; simulated pruning doesn't either.
 server.clear_history_view('failed')
 downloads.JOBS.clear();downloads.persist();downloads.refresh_bundle_blocks()
 assert downloads.bundle_is_blocked(page('denied'))
# Stale card, direct queue and history cannot fetch a blocked listing.
for fn in (lambda:server.queue_selected_release(page('denied')),lambda:server.queue_extra_release({'kind':'bundle','page':page('denied')}),lambda:downloads.enqueue('https://example.invalid/fixture.zip','fixture.zip',target={'kind':'bundle','release_page':page('denied')})):
 with patch.object(source_releases,'verify_extra',side_effect=AssertionError('must not contact source')):
  try:fn();raise AssertionError('blocked transfer accepted')
  except ValueError as e:assert 'blocklisted' in str(e)
# Backend filtering applies in both feed and search; other listings remain.
def record(slug):return {'kind':'bundle','page':page(slug),'title':'Fixture #1 – 2 (2000)','year':2000,'number':'','listed':int(time.time()),'tags':[]}
raw={'updated':1,'items':[],'extras':[record('denied'),record('ok')]}
# Since Discover only surfaces actionable bundles, supply a verified plan for
# the non-blocked listing so this test isolates the exact blocklist filter.
ready={'spec':{'numbers':['1','2'],'issue_years':{'1':'2000','2':'2000'}},'value':{'publisher':'Fixture'},'owned':0,'missing':2,'total':2}
with patch.object(source_releases,'bundle_status',return_value={page('denied'):'matched',page('ok'):'matched'}),patch.object(server,'bundle_download_plan',return_value=ready),patch.object(source_releases,'search',return_value={'items':raw['extras'],'next_page':None}):
 assert [x['page'] for x in server.source_feed(raw)['extras']]==[page('ok')]
 assert [x['page'] for x in server.discover_search('Fixture')['items']]==[page('ok')]
print('PASS: 404/410/wrong page, repeated 403; transient, cancelled, held, single-issue and recovered transfers excluded. Exact listing normalized, persists independently of history, feed/search and enqueue guarded.')

# A verified link without an actionable catalog plan stays hidden.
with patch.object(source_releases,'bundle_status',return_value={page('ok'):'matched'}),patch.object(server,'bundle_download_plan',return_value=None):
 assert server.source_feed(raw)['extras']==[]

assert not source_releases.recent_bundle(dict(record('old'),listed=time.time()-366*86400))
assert source_releases.recent_bundle(dict(record('recent'),listed=time.time()-364*86400))
