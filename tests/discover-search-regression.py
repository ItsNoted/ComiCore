import time,json,threading,urllib.request,urllib.error,http.cookiejar,sqlite3
from PIL import Image
import server,source_releases,getcomics,discover_cv_covers
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'items':[],'extras':[]}))
page='https://getcomics.org/other-comics/fixture-ignition-1-2026/'
a=f'<article class="post tag-ignition-press tag-non-0-day"><time datetime="2026-12-24"></time><a href="{page}"><img src="https://getcomics.org/share/uploads/fixture.jpg"/></a><a href="{page}">Fixture Ignition #1 (2026)</a></article>'
b='<article class="post tag-ignition-press"><time datetime="2026-12-22"></time><a href="https://getcomics.org/other-comics/fixture-ignition-2-2026/">Fixture Ignition #2 (2026)</a></article>'
c='<article><a href="https://getcomics.org/other-comics/fixture-tpb/">Fixture Ignition Vol. 1 (TPB) (2026)</a></article><article><a href="https://example.org/other-comics/fixture-1/">Fixture Ignition #3 (2026)</a></article>'
html=a+b+c;assert len(source_releases.parse_search(html,'Fixture Ignition'))==2
calls=[]
def mock(url):calls.append(url);assert '/?s=' in url;return html
getcomics.fetch=mock;getcomics.pause_until=lambda:0
listen=server.ThreadingHTTPServer(('127.0.0.1',18872),server.Handler);threading.Thread(target=listen.serve_forever,daemon=True).start()
base='http://127.0.0.1:18872';client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def req(path,d=None,op=client):
 r=urllib.request.Request(base+path,data=None if d is None else json.dumps(d).encode(),headers={'Origin':base,'Content-Type':'application/json'});return json.load(op.open(r,timeout=10))
assert req('/api/setup/password',{'password':'fixture-only-password'})['authenticated'];req('/api/setup/finish',{})
try:req('/api/source-releases/search?q=Fixture',op=urllib.request.build_opener());raise AssertionError('unauthenticated search allowed')
except urllib.error.HTTPError as e:assert e.code==401
r=req('/api/source-releases/search?q=Fixture+Ignition');assert len(r['items'])==2 and r['items'][0]['publisher']=='Ignition Press' and r['items'][0]['listing_date']=='2026-12-24',r
req('/api/source-releases/search?q=Fixture+Ignition');assert len(calls)==1
assert not source_releases.read()['items'] and source_releases.lookup_item(page)['title']=='Fixture Ignition'
# Exact selected search result can add a zero-file series without entering the news feed.
server.resolve_release_volume=lambda i:(_ for _ in ()).throw(ValueError('synthetic no CV'))
added=req('/api/source-releases/match-add',{'page':page});assert added['publisher']=='Ignition Press',added
assert not source_releases.read()['items']
# Prefer the exact source cover even when the regular source-cover manifest is absent.
name='a'*32+'.webp';Image.new('RGB',(120,180),'orange').save(discover_cv_covers.DIR/name,'WEBP')
discover_cv_covers.remember(page,{'cover':'/api/source-releases/cover/'+name,'source':'fixture'},86400)
assert server.source_series_cover(added['publisher'],added['series'])=='/api/source-releases/cover/'+name
assert len(server.source_only_gaps(added['publisher'],added['series'],[])['missing'])==1
print('PASS: authenticated search, exact titles, collection excluded, invalid host rejected, search cached and separate from news, selected Add works, cached source cover preferred.')

# Regression: a reserve larger than 80 may have covers only on owned titles.
# Every visible missing bundle must remain eligible beyond the old cutoff.
owned=[{'page':f'owned-{n}','kind':'bundle','listed':1000-n,'local':{'files':1}} for n in range(100)]
missing=[{'page':f'missing-{n}','kind':'bundle','listed':200-n,'local':None,'bundle_ready':True} for n in range(40)]
issue={'page':'new-single','kind':'issue','listed':2000,'local':None}
data={'items':[issue],'extras':owned+missing}
order=discover_cv_covers.cover_candidates(data,{'missing-1'},True)
assert order[0]['page']=='missing-0'
assert len([x for x in order if x['page'].startswith('missing-')])==39
assert order[-1]['page'].startswith('owned-')
assert discover_cv_covers.cover_candidates(data,set(),False)==[issue]
assert all(x['page']!='missing-2' for x in discover_cv_covers.cover_candidates({'items':[],'extras':[{**i,'cover':'/cached' if i['page']=='missing-2' else None} for i in missing]},set(),True))
print('PASS: all visible unowned bundle covers prioritized beyond former 80-item cap; cached/deferred releases and source pause respected.')

assert discover_cv_covers.normalize_source_image('http://getcomics.org/share/uploads/fixture.jpg')=='https://getcomics.org/share/uploads/fixture.jpg'
for url in ('http://evil.example/share/uploads/fixture.jpg','http://user@getcomics.org/share/uploads/fixture.jpg','http://getcomics.org/share/uploads/../secret.jpg','http://getcomics.org/download/fixture.zip','http://getcomics.org/share/uploads/fixture.jpg?key=secret'):
 assert discover_cv_covers.normalize_source_image(url) is None,url
assert not discover_cv_covers.safe_source_image('http://getcomics.org/share/uploads/fixture.jpg')
print('PASS: exact first-party HTTP cover metadata upgrades to HTTPS; insecure, foreign, unsafe or credentialed targets rejected.')
# WordPress image proxy OG values were being rejected for newly scanned bundles.
# Strict proxy validation, exact origin mapping and retry of uncached external images.
url='https://i0.wp.com/getcomics.org/share/uploads/fixture.jpg?fit=400%2C615&ssl=1'
assert discover_cv_covers.normalize_source_image(url)=='https://getcomics.org/share/uploads/fixture.jpg'
for bad in ('https://i0.wp.com/evil.example/share/uploads/fixture.jpg?fit=400%2C615&ssl=1','https://i0.wp.com/getcomics.org/share/uploads/../hidden.jpg','https://i0.wp.com/getcomics.org/share/uploads/fixture.jpg?token=secret','http://i0.wp.com/getcomics.org/share/uploads/fixture.jpg','https://i0.wp.com/getcomics.org/share/uploads/fixture.zip'):
 assert discover_cv_covers.normalize_source_image(bad) is None,bad
from email.utils import formatdate
rss=f'<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><item><title>Fixture Pack #1 – 2 (2026)</title><link>https://getcomics.org/other-comics/fixture-pack/</link><pubDate>{formatdate(time.time(),usegmt=True)}</pubDate><media:thumbnail url="{url.replace("&","&amp;")}"/></item></channel></rss>'
entry=source_releases.parse(rss.encode())[0];assert entry['search_cover']==url
assert discover_cv_covers.cover_candidates({'extras':[{**entry,'cover':url}]},set(),True)
assert not discover_cv_covers.cover_candidates({'extras':[{**entry,'cover':'/api/source-releases/cover/'+'a'*32+'.webp'}]},set(),True)
print('PASS: validated WordPress image proxy maps to first-party cover, explicit RSS media thumbnails preserved, and remote cover fields remain eligible for durable local caching.')
