import tempfile,pathlib
import release_notifications as n
with tempfile.TemporaryDirectory() as d:
 n.DB=pathlib.Path(d)/'alerts.sqlite3'
 def feed(at,items=(),extras=()):return {'updated':at,'channels':['a','b'],'items':list(items),'extras':list(extras)}
 def issue(page,when):return {'kind':'issue','title':'Synthetic series','number':'1','year':2026,'page':page,'listed':when}
 def bundle(page,when):return {'kind':'bundle','title':'Synthetic pack','page':page,'listed':when}
 a=issue('https://example.invalid/a',110);b=bundle('https://example.invalid/b',111)
 assert n.state()=={'issue':False,'bundle':False,'automatic_download':False,'unread':0,'items':[]}
 n.set_preference('issue',True,100)
 n.observe({},feed(120,[a],[b]),120);assert not n.state()['items']
 n.observe(feed(105),feed(120,[a],[b]),120)
 assert n.state()['unread']==1 and n.state()['items'][0]['kind']=='issue'
 n.observe(feed(105),feed(121,[{**a,'page':a['page']+'/'}],[b]),121)
 assert n.state()['unread']==1
 n.set_preference('bundle',True,125)
 n.observe(feed(120,[a],[b]),feed(130,[a,issue('https://example.invalid/old',115)],[b,bundle('https://example.invalid/c',126)]),130,eligible_bundles=['https://example.invalid/c'],confirmed_bundles=['https://example.invalid/c'])
 assert n.state()['unread']==2
 assert n.mark_read()['unread']==0
 n.set_preference('issue',False,140)
 n.observe(feed(135),feed(150,[issue('https://example.invalid/d',145)],[bundle('https://example.invalid/e',146)]),150,eligible_bundles=['https://example.invalid/e'],confirmed_bundles=['https://example.invalid/e'])
 assert n.state()['unread']==1 and any(r['kind']=='bundle' and not r['seen'] for r in n.state()['items'])
 n.set_preference('issue',True,155)
 n.set_preference('issue',True,160)
 n.observe(feed(150),feed(170,[issue('https://example.invalid/f',156),issue('https://example.invalid/g',151)]),170)
 assert n.state()['unread']==2
 try:n.set_preference('unknown',True)
 except ValueError:pass
 else:raise AssertionError('invalid preference accepted')
 print('Release notification regression passed: opt-in, separate/both, baseline, dedup, history, read, disable and re-enable.')
