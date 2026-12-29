"""Read the publisher's public release RSS; metadata only, never follow file links."""
import datetime as dt, email.utils, json, os, pathlib, re, tempfile, time, urllib.request, urllib.error, urllib.parse, xml.etree.ElementTree as ET, sqlite3
import getcomics
from html.parser import HTMLParser
BASE=pathlib.Path(__file__).resolve().parent
CACHE=BASE/'data'/'getcomics-releases.json'
FEED='https://getcomics.org/tag/0-day/feed/'
def read():
    try:
        d=json.loads(CACHE.read_text());return d if isinstance(d.get('items'),list) else {'updated':0,'items':[]}
    except (OSError,ValueError):return {'updated':0,'items':[]}
def feed_cover(item):
    def safe(url):
        u=urllib.parse.urlsplit(url or '')
        return url if u.scheme=='https' and u.netloc=='getcomics.org' and not u.fragment and re.search(r'\.(?:jpg|jpeg|png|webp)$',u.path,re.I) and not u.path.startswith('/dls/') else None
    for el in item.iter():
        if el.tag.rsplit('}',1)[-1] in ('thumbnail','content','enclosure'):
            candidate=safe(el.get('url'))
            if candidate:return candidate
    class FirstImage(HTMLParser):
        def __init__(self):super().__init__();self.url=None
        def handle_starttag(self,tag,attrs):
            if tag=='img' and not self.url:
                attrs=dict(attrs);self.url=safe(attrs.get('src')) or safe(attrs.get('data-src'))
    parser=FirstImage()
    for html in [item.findtext('description') or '']+[el.text or '' for el in item if el.tag.rsplit('}',1)[-1]=='encoded']:
        try:parser.feed(html)
        except ValueError:pass
        if parser.url:return parser.url
    return None

def parse(body):
    if len(body)>2_000_000 or re.search(br'<!DOCTYPE|<!ENTITY',body,re.I):raise ValueError('Unexpected RSS')
    root=ET.fromstring(body)
    if root.tag!='rss':raise ValueError('Unexpected RSS format')
    items=[]
    for i in root.findall('./channel/item'):
        title=' '.join((i.findtext('title') or '').split())
        page=(i.findtext('link') or '').strip()
        if not getcomics.safe_page(page):continue
        m=re.fullmatch(r'(.+?)\s*#\s*0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)',title)
        if not m:continue  # no bundles, collections, unofficial editions or unnumbered items
        tags=[str(x.text or '')[:100] for x in i.findall('category') if x.text]
        if any(t.casefold() in ('tpb','fan-made','non-english') for t in tags):continue
        try:listed=int(email.utils.parsedate_to_datetime(i.findtext('pubDate')).timestamp())
        except (TypeError,ValueError,OverflowError):continue
        if not 0<listed<=time.time()+3600:continue
        items.append({'title':m[1].strip(),'number':m[2],'year':int(m[3]),'listed':listed,'page':page,'tags':tags,'cover':feed_cover(i)})
    return items
def refresh():
    d=read();now=int(time.time());merged={i['page']:i for i in d['items'] if i['listed']>=now-30*86400 and '0-day' in [t.casefold() for t in i['tags']]}
    # Collect at least 100 single issues on the initial scan, then refresh recent pages.
    pages=16 if d.get('channel')!=FEED or len(merged)<100 else 2
    for n in range(1,pages+1):
        url=FEED if n==1 else FEED+'?paged='+str(n)
        req=urllib.request.Request(url,headers={'User-Agent':'SillyComicViewer/1.0 (personal library release metadata)','Accept':'application/rss+xml,application/xml'})
        if getcomics.pause_until()>time.time():raise getcomics.SourceError('GetComics requested a pause')
        try:
            with getcomics.OPENER.open(req,timeout=12) as r:
                if r.url!=url or not any(x in (r.headers.get('Content-Type') or '') for x in ('xml','rss')):raise ValueError('Unexpected feed response')
                for item in parse(r.read(2_000_001)):merged[item['page']]=item
        except urllib.error.HTTPError as e:
            if e.code in (429,503):getcomics.record_pause(e)
            raise
        if n>=2 and len(merged)>=100:break
        if n<pages:time.sleep(2.5)
    result={'updated':now,'channel':FEED,'items':sorted(merged.values(),key=lambda i:(i['listed'],i['page']),reverse=True)[:500]}
    with tempfile.NamedTemporaryFile('w',dir=CACHE.parent,delete=False,encoding='utf8') as f:
        json.dump(result,f,ensure_ascii=False);f.flush();os.fsync(f.fileno());name=f.name
    os.replace(name,CACHE)
    return result

CHECKS=BASE/'data'/'getcomics-release-checks.sqlite3'
def check_conn():
    c=sqlite3.connect(CHECKS,timeout=3);c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE IF NOT EXISTS checks(page TEXT PRIMARY KEY,state TEXT NOT NULL,message TEXT,checked_at INTEGER NOT NULL)')
    return c
def checks():
    with check_conn() as c:return {r['page']:dict(r) for r in c.execute('SELECT * FROM checks')}
def verify(page, include_direct=False):
    item=next((i for i in read()['items'] if i['page']==page),None)
    if not item:raise ValueError('Listing is not in the current source feed')
    if getcomics.pause_until()>time.time():return {'state':'temporary','message':'GetComics requested a pause','checked_at':int(time.time())}
    with getcomics.LOCK:
        try:
            p=getcomics.Page();p.feed(getcomics.fetch(item['page']))
            if not getcomics.title_match(' '.join(' '.join(p.h1).split()),item['title'],item['number'],item['year']):
                result={'state':'unavailable','message':'The page no longer matches this issue.'}
            elif (direct:=getcomics.choose_direct(p,item['title'],item['number'],item['year'])):
                result={'state':'matched','message':None}
                if include_direct:result['direct']=direct
            elif any(l.casefold()=='download now' and getcomics.safe_dl(u) and getcomics.group_identity(g,item['title'],item['number'],item['year']) for l,u,g in p.group_links):result={'state':'ambiguous','message':'English links found; edition choice needed.'}
            else:result={'state':'unavailable','message':'No verified English direct file link.'}
        except (getcomics.SourceError,ValueError,OSError):result={'state':'temporary','message':'Source did not respond; try again.'}
    result['checked_at']=int(time.time())
    if getcomics.pause_until()<=time.time():
        with check_conn() as c:c.execute('INSERT OR REPLACE INTO checks VALUES (?,?,?,?)',(page,result['state'],result['message'],result['checked_at']))
    return result
def pending():
    old=checks()
    return [i for i in read()['items'] if i['page'] not in old]


def registrations():
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS registrations(page TEXT PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL)')
        return {r['page']:(r['publisher'],r['series']) for r in c.execute('SELECT * FROM registrations')}

def register(page,publisher,series):
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS registrations(page TEXT PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL)')
        c.execute('INSERT OR REPLACE INTO registrations VALUES (?,?,?)',(page,publisher,series))


def metadata():
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS release_metadata(page TEXT PRIMARY KEY, state TEXT NOT NULL, value TEXT, checked_at INTEGER NOT NULL)')
        return {r['page']:{'state':r['state'],'value':json.loads(r['value']) if r['value'] else None,'checked_at':r['checked_at']} for r in c.execute('SELECT * FROM release_metadata')}

def save_metadata(page,state,value=None):
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS release_metadata(page TEXT PRIMARY KEY, state TEXT NOT NULL, value TEXT, checked_at INTEGER NOT NULL)')
        c.execute('INSERT OR REPLACE INTO release_metadata VALUES (?,?,?,?)',(page,state,json.dumps(value,ensure_ascii=False) if value else None,int(time.time())))
