import os,tempfile,sys,pathlib,threading,time,sqlite3,hashlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
threading.Thread.start=lambda self:None
import release_notifications as n
with tempfile.TemporaryDirectory() as tmp:
 n.DB=pathlib.Path(tmp)/'alerts.sqlite3'
 now=10000;n.set_preference('bundle',True,now-100);n.set_preference('issue',True,now-100)
 prev={'updated':now-50,'channels':['feed'],'items':[],'extras':[]}
 single={'kind':'issue','title':'New issue','number':'2','year':2026,'page':'https://example.test/single/','listed':now-10}
 weekly={'kind':'bundle','title':'Weekly Pack','page':'https://example.test/weekly/','listed':now-9}
 pack={'kind':'bundle','title':'Small #1 – 2 (2026)','page':'https://example.test/small/','listed':now-8}
 n.observe(prev,{'items':[single],'extras':[weekly,pack]},now,eligible_bundles=[pack['page'].rstrip('/')])
 assert n.state()['unread']==1
 n.confirm_bundle(pack['page'],now+10)
 a=n.state();assert a['unread']==2 and [r['title'] for r in a['items']]==[pack['title'],'New issue #2 (2026)']
 assert n.visible_state(a,[single['page']])['unread']==1
 assert n.visible_state(a,[single['page']])['items'][0]['page']==single['page']
 n.confirm_bundle(pack['page'],now+11);assert n.state()['unread']==2
print('Notification eligibility, delayed bundle confirmation, focus identity and dedup passed.')
