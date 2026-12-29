import json,time,io,email.utils
from unittest.mock import patch
import source_releases as s,getcomics
now=time.time()
items=[{'page':f'https://getcomics.org/other-comics/fixture-{i}/','kind':'bundle','title':f'Fixture {i} #1 – 2 (2026)','number':'','year':2026,'listed':int(now)-i,'tags':['Marvel Comics']} for i in range(160)]
regs={x['page']:['Marvel','Fixture'] for x in items[:142]}
s.RECENT_BUNDLE_SCAN.write_text(json.dumps({'page':159,'next_at':now+43200,'version':4,'goal':160}))
class Response(io.BytesIO):
 def __init__(self,url,body):super().__init__(body);self.url=url;self.headers={'Content-Type':'application/rss+xml'}
class Opener:
 def __init__(self):self.urls=[]
 def open(self,req,timeout):
  self.urls.append(req.full_url)
  stamp=email.utils.formatdate(now,usegmt=True)
  return Response(req.full_url,('<rss><channel><item><title>Fixture New #1 – 2 (2026)</title><link>https://getcomics.org/other-comics/new-fixture/</link><pubDate>'+stamp+'</pubDate></item></channel></rss>').encode())
op=Opener();saved=[]
with patch.object(s,'recent_bundle_items',return_value=items),patch.object(s,'registrations',return_value=regs),patch.object(s,'remember_search',side_effect=lambda x:saved.extend(x)),patch.object(getcomics,'OPENER',op),patch.object(getcomics,'pause_until',return_value=0):
 s.recent_bundle_step()
 state=json.loads(s.RECENT_BUNDLE_SCAN.read_text())
 assert state['goal']==342 and state['page']==160 and state['version']==5,state
 assert op.urls==[s.EXTRA_FEED+'?paged=159'] and len(saved)==1
 assert state['next_at']>=now+5
 s.recent_bundle_step();assert len(op.urls)==1
with patch.object(s,'recent_bundle_items',return_value=items),patch.object(s,'registrations',return_value=regs),patch.object(getcomics,'OPENER',op),patch.object(getcomics,'pause_until',return_value=now+3600):
 state['next_at']=now-1;s.RECENT_BUNDLE_SCAN.write_text(json.dumps(state));s.recent_bundle_step();assert len(op.urls)==1
print('PASS: reserve goal accounts for 142 registered packs, resumes cursor instead of rescanning, retains 5-second pacing and honors provider pause.')

class Malformed(Opener):
 def open(self,req,timeout):
  self.urls.append(req.full_url);return Response(req.full_url,b'<rss><channel>&invalid;</channel></rss>')
op=Malformed()
with patch.object(s,'recent_bundle_items',return_value=items),patch.object(s,'registrations',return_value=regs),patch.object(s,'remember_search') as remember,patch.object(getcomics,'OPENER',op),patch.object(getcomics,'pause_until',return_value=0):
 state['next_at']=now-1;s.RECENT_BUNDLE_SCAN.write_text(json.dumps(state));s.recent_bundle_step();new=json.loads(s.RECENT_BUNDLE_SCAN.read_text())
 assert new['page']==state['page'] and new['next_at']>=now+300 and not remember.called
 s.recent_bundle_step();assert len(op.urls)==1
print('PASS: malformed XML retains scan cursor and backs off for five minutes instead of immediately repeating.')

with patch.object(s,'recent_bundle_items',return_value=items),patch.object(s,'registrations',return_value=regs),patch.object(s,'remember_search') as remember,patch.object(getcomics,'OPENER',op),patch.object(getcomics,'pause_until',return_value=0):
 for i in range(2):
  new['next_at']=now-1;s.RECENT_BUNDLE_SCAN.write_text(json.dumps(new));s.recent_bundle_step();new=json.loads(s.RECENT_BUNDLE_SCAN.read_text())
 assert new['page']==state['page']+1 and new['last_malformed_page']==state['page'] and new['next_at']>=now+300 and not remember.called
print('PASS: three spaced malformed XML failures advance bounded cursor and preserve last failed page; no hammering or unverified entries.')
