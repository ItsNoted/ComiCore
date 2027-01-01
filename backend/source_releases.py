"""Read the publisher's public release RSS; metadata only, never follow file links."""
import datetime as dt, email.utils, json, os, pathlib, re, tempfile, time, urllib.request, urllib.error, urllib.parse, xml.etree.ElementTree as ET, sqlite3
import getcomics
import release_notifications
import logging
import threading
from html.parser import HTMLParser
BASE=pathlib.Path(__file__).resolve().parent
CACHE=BASE/'data'/'getcomics-releases.json'
FEED='https://getcomics.org/tag/0-day/feed/'
EXTRA_FEED='https://getcomics.org/tag/non-0-day/feed/'
FEEDS=(FEED,EXTRA_FEED)
def read():
    try:
        d=json.loads(CACHE.read_text());return d if isinstance(d.get('items'),list) else {'updated':0,'items':[]}
    except (OSError,ValueError):return {'updated':0,'items':[]}
def classify(title,tags):
    flags={t.casefold() for t in tags}
    if flags & {'fan-made','non-english'} or re.search(r'(?i)\bfan[- ]made\b',title):return None
    year=re.search(r'\(((?:18|19|20)\d{2})(?:[-–](?:18|19|20)\d{2})?\)\s*$',title)
    # Explicit multi-issue ranges are bundles; collected editions remain separate.
    if re.search(r'(?i)\bweekly pack\b|#\s*\d+\s*(?:[-–+,&]|and)\s*\d+',title):return ('bundle',title,'',int(year[1]) if year else None)
    if flags & {'tpb','omnibus','collection','graphic novel'} or re.search(r'(?i)\b(?:tpb|omnibus|compendium|collected edition|collection|deluxe edition|graphic novel|epic collection)\b',title):return ('collection',title,'',int(year[1]) if year else None)
    m=re.fullmatch(r'(.+?)\s*#\s*0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)',title)
    if m:return ('issue',m[1].strip(),m[2],int(m[3]))
    if re.search(r'(?i)\bvol\.?\s+\d+',title):return ('collection',title,'',int(year[1]) if year else None)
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
        tags=[str(x.text or '')[:100] for x in i.findall('category') if x.text]
        result=classify(title,tags)
        if not result:continue
        kind,name,num,year=result
        try:listed=int(email.utils.parsedate_to_datetime(i.findtext('pubDate')).timestamp())
        except (TypeError,ValueError,OverflowError):continue
        if not 0<listed<=time.time()+3600:continue
        # Explicit RSS media thumbnails belong to this exact item. Never
        # treat arbitrary article hyperlinks or enclosure downloads as covers.
        thumbnails=[]
        for element in i:
            if element.tag=='{http://search.yahoo.com/mrss/}thumbnail' or (element.tag=='{http://search.yahoo.com/mrss/}content' and (element.get('medium')=='image' or str(element.get('type','')).startswith('image/'))):
                if thumb:=safe_thumb(element.get('url')):thumbnails.append(thumb)
        item={'title':name,'number':num,'year':year or dt.datetime.fromtimestamp(listed,dt.timezone.utc).year,'listed':listed,'page':page,'tags':tags,'kind':kind}
        if thumbnails:item['search_cover']=thumbnails[0]
        items.append(item)
    return items

def refresh():
    d=read();now=int(time.time());merged={i['page']:{**i,'kind':i.get('kind','issue')} for i in d['items']+d.get('extras',[]) if i['listed']>=now-30*86400}
    first=d.get('channels')!=list(FEEDS)
    count=sum(i['kind']=='issue' for i in merged.values())
    for feed in FEEDS:
        pages=(16 if count<100 else 2) if feed==FEED else (5 if first else 2)
        for n in range(1,pages+1):
            url=feed if n==1 else feed+'?paged='+str(n)
            req=urllib.request.Request(url,headers={'User-Agent':'SillyComicViewer/1.0 (personal library release metadata)','Accept':'application/rss+xml,application/xml'})
            if getcomics.pause_until()>time.time():raise getcomics.SourceError('GetComics requested a pause')
            try:
                getcomics.reserve_request()
                with getcomics.OPENER.open(req,timeout=12) as r:
                    if r.url!=url or not any(x in (r.headers.get('Content-Type') or '') for x in ('xml','rss')):raise ValueError('Unexpected feed response')
                    for item in parse(r.read(2_000_001)):merged[item['page']]=item
            except urllib.error.HTTPError as e:
                if getcomics.should_pause(e):getcomics.record_pause(e)
                raise
            count=sum(i['kind']=='issue' for i in merged.values())
            if feed==FEED and n>=2 and count>=100:break
            if n<pages:time.sleep(2.5)
        if feed==FEED:time.sleep(2.5)
    ordered=sorted(merged.values(),key=lambda i:(i['listed'],i['page']),reverse=True)
    result={'updated':now,'channel':FEED,'channels':list(FEEDS),'items':[i for i in ordered if i['kind']=='issue'][:500],'extras':[i for i in ordered if i['kind']=='bundle'][:200]}
    with tempfile.NamedTemporaryFile('w',dir=CACHE.parent,delete=False,encoding='utf8') as f:
        json.dump(result,f,ensure_ascii=False);f.flush();os.fsync(f.fileno());name=f.name
    os.replace(name,CACHE)
    try:release_notifications.observe(d,result,eligible_bundles=[i['page'].rstrip('/') for i in result['extras'] if small_bundle(i) and recent_bundle(i,now)],confirmed_bundles=[p.rstrip('/') for p,v in bundle_status().items() if v=='matched'])
    except (OSError,ValueError,sqlite3.Error):logging.exception("Release notification recording deferred")
    return result

def bundle_range(item):
    # Recognize only explicit numeric ranges/sets from one titled release.
    m=re.fullmatch(r'(.+?)\s*#\s*(\d+(?:\s*(?:[-–+,])\s*\d+)+)\s*\(((?:18|19|20)\d{2})(?:[-–]((?:18|19|20)\d{2}))?\)',str(item.get('title','')))
    if not m:return None
    nums=set()
    for part in re.split(r'\s*[+,]\s*',m[2]):
        ns=re.split(r'\s*[-–]\s*',part)
        if len(ns)==1:lo=hi=int(ns[0])
        elif len(ns)==2:lo,hi=map(int,ns)
        else:return None
        if not 0<=lo<=hi<=10000 or hi-lo>1000:return None
        nums.update(range(lo,hi+1))
    if not nums or len(nums)>1000:return None
    return {'title':m[1].strip(),'numbers':[str(n) for n in sorted(nums)],'year':int(m[3]),'end_year':int(m[4] or m[3])}
def normalized_extra_title(title):
    title=re.sub(r'\s*\(((?:18|19|20)\d{2})(?:[-–](?:18|19|20)\d{2})?\)\s*$', '', str(title or ''))
    title=re.sub(r'\s*\(TPB\)\s*',' ',title,flags=re.I)
    return getcomics.norm(title)

def extra_direct(page,item):
    # Reuse the existing manual source link safety checks. An unambiguous,
    # exact English release is required; never choose a random link in a pack.
    heading=' '.join(' '.join(page.h1).split())
    if getcomics.norm(heading)!=getcomics.norm(item['title']):return None
    expected=normalized_extra_title(item['title']);year=str(item['year'])
    candidates={}
    for label,u,group in page.group_links:
        if not group or group[1].casefold()!='english' or group[2]!=year or label.casefold() not in ('download now','download all','download all in one','all in one download') or not getcomics.safe_dl(u):continue
        name=group[0]
        edition=re.search(r'\s*\((digital|scan)\)\s*$',name,re.I)
        rank={'digital':0,'scan':2}.get(edition[1].lower(),1) if edition else 1
        if edition:name=name[:edition.start()]
        if normalized_extra_title(name)==expected:candidates.setdefault(rank,set()).add(u)
    if not candidates:return None
    best=candidates[min(candidates)]
    return next(iter(best)) if len(best)==1 else None

def verify_extra(item):
    if item.get('kind') not in ('bundle','collection') or not getcomics.safe_page(item['page']):raise ValueError('Invalid release type')
    with getcomics.LOCK:
        if getcomics.pause_until()>time.time():return {'state':'temporary','message':getcomics.pause_message()}
        try:
            page=getcomics.Page();page.feed(getcomics.fetch(item['page']));direct=extra_direct(page,item)
            return {'state':'matched','direct':direct} if direct else {'state':'unavailable','message':'No single verified English archive for this exact release.'}
        except (getcomics.SourceError,ValueError,OSError):return {'state':'temporary','message':'Release source temporarily unavailable.'}

SEARCH_FILE=CACHE.parent/'getcomics-search-metadata.json'
SEARCH_LOCK=threading.RLock()
QUERY_CACHE={}
NEXT_SEARCH_AT=0.0

def safe_thumb(url):
    if not isinstance(url,str) or len(url)>1024:return None
    u=urllib.parse.urlsplit(url)
    if u.scheme!='https' or u.fragment or u.username or u.password:return None
    if u.netloc=='getcomics.org':
        path=u.path
        if u.query:return None
    elif u.netloc in ('i0.wp.com','i1.wp.com','i2.wp.com') and u.path.startswith('/getcomics.org/share/uploads/'):
        path=u.path[len('/getcomics.org'):]
        params=urllib.parse.parse_qsl(u.query,keep_blank_values=True)
        if any(k not in ('fit','resize','ssl') or (k=='ssl' and v!='1') or (k in ('fit','resize') and (not re.fullmatch(r'\d{1,4},\d{1,4}',v) or any(int(n)>1600 for n in v.split(',')))) for k,v in params):return None
    else:return None
    decoded=urllib.parse.unquote(path)
    return url if decoded.startswith('/share/uploads/') and '..' not in pathlib.PurePosixPath(decoded).parts and not any(ord(c)<32 or c=='\\' for c in decoded) and pathlib.PurePosixPath(decoded).suffix.lower() in ('.jpg','.jpeg','.png','.webp') else None

class SearchArticles(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.article=None;self.a=None;self.bits=[];self.items=[];self.pages=set()
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='a':
            u=urllib.parse.urlsplit(urllib.parse.urljoin(getcomics.ORIGIN,a.get('href','')))
            m=re.fullmatch(r'/page/(\d+)/',u.path)
            if u.netloc=='getcomics.org' and m and u.query.startswith('s='):self.pages.add(int(m[1]))
        if tag=='article':
            classes=a.get('class','').split();self.article={'tags':[x[4:] for x in classes if x.startswith('tag-')],'image':None,'date':None,'links':[]};self.a=None
        elif self.article is not None:
            if tag=='a':self.a=urllib.parse.urljoin(getcomics.ORIGIN,a.get('href',''));self.bits=[]
            elif tag=='time' and not self.article['date']:
                value=a.get('datetime','');m=re.match(r'^((?:18|19|20)\d{2}-\d{2}-\d{2})',value)
                if m:self.article['date']=m[1]
            elif tag=='img' and not self.article['image']:
                self.article['image']=safe_thumb(a.get('data-src')) or safe_thumb(a.get('src'))
    def handle_data(self,data):
        if self.a is not None:self.bits.append(data)
    def handle_endtag(self,tag):
        if tag=='a' and self.a is not None and self.article is not None:
            self.article['links'].append((' '.join(' '.join(self.bits).split()),self.a));self.a=None
        elif tag=='article' and self.article is not None:
            article=self.article;self.article=None;self.a=None
            for label,page in article['links']:
                tags=article['tags'];matched=classify(label,tags)
                if not matched or matched[0] not in ('issue','bundle') or not getcomics.safe_page(page):continue
                kind,title,number,year=matched
                if year is None or year>dt.datetime.now(dt.timezone.utc).year or any(t in ('fan-made','non-english') for t in tags):continue
                # Date-only source stamps are displayed as dates, never invented exact times.
                date=article['date'];listed=None
                if date:
                    try:listed=int(dt.datetime.fromisoformat(date+'T12:00:00+00:00').timestamp())
                    except ValueError:date=None
                self.items.append({'kind':kind,'title':title,'number':number,'year':year,'listed':listed or 0,'listing_date':date,'page':page,'tags':tags,'search_cover':article['image'],'search_result':True});break

def parse_search(html,query=''):
    p=SearchArticles();p.feed(html);items={i['page']:i for i in p.items}
    tokens=[getcomics.norm(x) for x in query.split() if getcomics.norm(x)]
    return [i for i in items.values() if all(t in getcomics.norm(i['title']+' '+i['number']+' '+str(i['year'])+' '+' '.join(i['tags'])) for t in tokens)]

def read_search():
    try:return json.loads(SEARCH_FILE.read_text())
    except (OSError,ValueError):return {}

def remember_search(items):
    with SEARCH_LOCK:
        now=int(time.time());records=read_search();regs=registrations()
        for i in items:records[i['page']]={'at':now,'item':i}
        records={k:v for k,v in records.items() if k in regs or v.get('at',0)>=now-7*86400}
        retained={k:v for k,v in records.items() if k in regs};recent=sorted(((k,v) for k,v in records.items() if k not in regs),key=lambda x:x[1].get('at',0),reverse=True)[:1000];retained.update(recent)
        with tempfile.NamedTemporaryFile('w',dir=SEARCH_FILE.parent,delete=False,encoding='utf8') as f:json.dump(retained,f,ensure_ascii=False);f.flush();os.fsync(f.fileno());name=f.name
        os.replace(name,SEARCH_FILE)

def lookup_item(page):
    feed=read();i=next((i for i in feed['items']+feed.get('extras',[]) if i['page']==page),None)
    if i:return i
    if not getcomics.safe_page(page):return None
    entry=read_search().get(page) or {}
    if entry.get('at',0)<time.time()-7*86400 and page not in registrations():return None
    return entry.get('item')

def search(query,start=1):
    global NEXT_SEARCH_AT
    query=' '.join(str(query or '').split())[:100]
    if len(query)<3:return {'items':[],'state':'short'}
    start=max(1,min(999,int(start)));key=(query.casefold(),start);now=time.time()
    with SEARCH_LOCK:
        cached=QUERY_CACHE.get(key)
        if cached and cached[0]>now:return {**cached[1],'state':'cached'}
        if getcomics.pause_until()>now:return {'items':[],'state':'temporary','message':getcomics.pause_message()}
        if not getcomics.LOCK.acquire(timeout=5):return {'items':[],'state':'temporary','message':'Source busy; try again shortly.'}
        try:
            items={};next_page=None
            # Broad searches often start with several pages of collected editions.
            # Scan a bounded window and keep a cursor so the user can continue.
            for page in range(start,min(start+6,1000)):
                delay=NEXT_SEARCH_AT-time.monotonic()
                if delay>0:time.sleep(delay)
                if getcomics.pause_until()>time.time():break
                NEXT_SEARCH_AT=time.monotonic()+2.5
                path='/' if page==1 else '/page/'+str(page)+'/'
                html=getcomics.fetch(getcomics.ORIGIN+path+'?'+urllib.parse.urlencode({'s':query}))
                parsed=SearchArticles();parsed.feed(html)
                for item in parse_search(html,query):items[item['page']]=item
                next_page=page+1 if page+1 in parsed.pages and page<999 else None
                if not next_page or len(items)>=24:break
            items=list(items.values())
        except (getcomics.SourceError,ValueError):return {'items':[],'state':'temporary','message':getcomics.pause_message() if getcomics.pause_until()>time.time() else 'GetComics search temporarily unavailable.'}
        finally:getcomics.LOCK.release()
        remember_search(items);response={'items':items,'state':'ok','next_page':next_page};QUERY_CACHE[key]=(time.time()+900,response)
        if len(QUERY_CACHE)>128:
            for k in list(QUERY_CACHE)[:32]:QUERY_CACHE.pop(k,None)
        return response

CHECKS=BASE/'data'/'getcomics-release-checks.sqlite3'
def check_conn():
    c=sqlite3.connect(CHECKS,timeout=3);c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE IF NOT EXISTS checks(page TEXT PRIMARY KEY,state TEXT NOT NULL,message TEXT,checked_at INTEGER NOT NULL)')
    return c
def bundle_status():
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS bundle_links(page TEXT PRIMARY KEY,state TEXT NOT NULL,expires INTEGER NOT NULL)')
        return {r['page']:r['state'] for r in c.execute('SELECT * FROM bundle_links WHERE expires>?',(int(time.time()),))}
def check_bundle(item):
    result=verify_extra(item)
    state=result['state']
    ttl=86400 if state=='matched' else 6*3600 if state=='unavailable' else 3600
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS bundle_links(page TEXT PRIMARY KEY,state TEXT NOT NULL,expires INTEGER NOT NULL)')
        c.execute('INSERT OR REPLACE INTO bundle_links VALUES (?,?,?)',(item['page'],state,int(time.time())+ttl))
    if state=='matched' and small_bundle(item) and recent_bundle(item):
        try:release_notifications.confirm_bundle(item['page'])
        except (OSError,sqlite3.Error):logging.exception('Release notification recording deferred')
    return state
RECENT_BUNDLE_SCAN=CACHE.parent/'recent-bundle-scan.json'
RECENT_BUNDLE_DISPLAY=50
RECENT_BUNDLE_MAX=500
RECENT_BUNDLE_MAX_PAGES=480
RECENT_BUNDLE_AGE=365*86400
RECENT_BUNDLE_SCAN_VERSION=5
def small_bundle(item):
    spec=bundle_range(item)
    return bool(item.get('kind')=='bundle' and spec and 2<=len(spec['numbers'])<=30)
def recent_bundle(item,now=None):
    now=time.time() if now is None else now
    listed=item.get('listed',0)
    return bool(item.get('kind')=='bundle' and isinstance(listed,(int,float)) and not isinstance(listed,bool) and now-RECENT_BUNDLE_AGE<=listed<=now+3600)

def recent_bundle_items():
    # Feed and recent search metadata share exact source identity; only the
    # verified direct-link subset is eligible for the empty-query list.
    state=bundle_status()
    candidates=read().get('extras',[])+[r['item'] for r in read_search().values()]
    unique={i['page']:i for i in candidates if small_bundle(i) and state.get(i['page'])=='matched' and recent_bundle(i)}
    return sorted(unique.values(),key=lambda i:(i['listed'],i['page']),reverse=True)[:RECENT_BUNDLE_MAX]
def metadata_bundle_items():
    # Only recently posted search hits are eligible for metadata enrichment.
    # Older cached listings remain available for historical receipts.
    matched=bundle_status();now=time.time()
    search=[r['item'] for r in read_search().values() if r.get('at',0)>now-86400 and recent_bundle(r.get('item',{}),now) and small_bundle(r.get('item',{})) and matched.get(r['item']['page'])=='matched']
    search=sorted(search,key=lambda i:(i.get('listed',0),i['page']),reverse=True)[:100]
    out={i['page']:i for i in recent_bundle_items()+search}
    return list(out.values())

def recent_bundle_step(available=None):
    # Never run on a page request. Advance one metadata feed page at a time,
    # wait between calls, and preserve progress across restarts.
    try:s=json.loads(RECENT_BUNDLE_SCAN.read_text())
    except (OSError,ValueError):s={}
    now=time.time()
    recent=recent_bundle_items()
    owned_pages=set(registrations()) & {i['page'] for i in recent}
    goal=min(RECENT_BUNDLE_MAX,max(240,200+len(owned_pages)))
    if s.get('version')!=RECENT_BUNDLE_SCAN_VERSION:
        # Continue the older bounded scan instead of starting it over.
        s={'page':max(1,int(s.get('page',1))) if s.get('version') else (33 if len(recent)>=20 else 1),'next_at':0,'version':RECENT_BUNDLE_SCAN_VERSION,'goal':goal}
    # In local-only mode replenish against the actual number of unowned,
    # actionable bundles, rather than raw history including consumed packs.
    # Preserve existing 429/503 pauses and end-of-feed cooldown. On the
    # first policy transition only, wake a long scheduled inventory sleep.
    local_policy=available is not None
    if local_policy and s.get('policy')!='missing-v1' and available<RECENT_BUNDLE_DISPLAY and s.get('next_at',0)>now+3600:
        s['next_at']=now
    # A shrinking pool (including an age cutoff) must not bypass the existing cooldown.
    if s.get('next_at',0)>now and (local_policy or goal<=s.get('goal',goal)):return
    if (available>=RECENT_BUNDLE_DISPLAY if local_policy else len(recent)>=goal):
        s={'page':max(1,int(s.get('page',1))),'next_at':now+12*3600,'version':RECENT_BUNDLE_SCAN_VERSION,'goal':goal,'reason':'supply'}
    else:
        page=max(1,min(RECENT_BUNDLE_MAX_PAGES,int(s.get('page',1))))
        url=EXTRA_FEED if page==1 else EXTRA_FEED+'?paged='+str(page)
        if getcomics.pause_until()>now:return
        with getcomics.LOCK:
            if getcomics.pause_until()>time.time():return
            req=urllib.request.Request(url,headers={'User-Agent':'SillyComicViewer/1.0 (personal library release metadata)','Accept':'application/rss+xml,application/xml'})
            try:
                getcomics.reserve_request()
                with getcomics.OPENER.open(req,timeout=12) as r:
                    if r.url!=url or not any(x in (r.headers.get('Content-Type') or '') for x in ('xml','rss')):raise ValueError('Unexpected RSS response')
                    entries=parse(r.read(2_000_001))
                candidates=[i for i in entries if small_bundle(i) and recent_bundle(i,now)]
                if candidates:remember_search(candidates)
                end=page>=RECENT_BUNDLE_MAX_PAGES or not entries or (min(i['listed'] for i in entries)<now-RECENT_BUNDLE_AGE)
                s={'page':1 if end else page+1,'next_at':now+(12*3600 if end else 5)}
            except getcomics.ProviderPaused:return
            except urllib.error.HTTPError as e:
                if getcomics.should_pause(e):getcomics.record_pause(e)
                s={'page':page,'next_at':max(now+(3600 if e.code==403 else 300),getcomics.pause_until())}
            except ET.ParseError:
                failures=int(s.get('xml_failures',0))+1
                # Malformed XML is not a rate-limit signal. Record the skipped
                # cursor after three spaced failures; never reset on restart.
                s={'page':page,'next_at':now+300,'xml_failures':failures} if failures<3 else {'page':page+1 if page<RECENT_BUNDLE_MAX_PAGES else 1,'next_at':now+300,'last_malformed_page':page}
            except (OSError,ValueError):s={'page':page,'next_at':now+300}
    s.update(version=RECENT_BUNDLE_SCAN_VERSION,goal=goal)
    if local_policy:s.update(policy='missing-v1',available=int(available))
    with tempfile.NamedTemporaryFile('w',dir=RECENT_BUNDLE_SCAN.parent,delete=False) as f:json.dump(s,f);f.flush();os.fsync(f.fileno());name=f.name
    os.replace(name,RECENT_BUNDLE_SCAN)
def pending_bundles():
    seen=bundle_status()
    items=read().get('extras',[])+[r['item'] for r in read_search().values() if r.get('at',0)>time.time()-86400 and r.get('item',{}).get('kind')=='bundle']
    return [i for i in {r['page']:r for r in items if recent_bundle(r)}.values() if i['page'] not in seen]
def checks():
    with check_conn() as c:return {r['page']:dict(r) for r in c.execute('SELECT * FROM checks')}
def verify(page, include_direct=False):
    item=lookup_item(page)
    if not item:raise ValueError('Listing is not in the current source feed or search results')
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


def bundle_catalog_states():
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS bundle_catalog_state(page TEXT PRIMARY KEY,state TEXT NOT NULL,message TEXT,next_at INTEGER NOT NULL)')
        return {r['page']:dict(r) for r in c.execute('SELECT * FROM bundle_catalog_state')}

def save_bundle_catalog_state(page,state,message,next_at):
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS bundle_catalog_state(page TEXT PRIMARY KEY,state TEXT NOT NULL,message TEXT,next_at INTEGER NOT NULL)')
        c.execute('INSERT OR REPLACE INTO bundle_catalog_state VALUES (?,?,?,?)',(page,state,message,int(next_at)))

def source_bundle_records():
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS source_bundle_records(page TEXT PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL,run TEXT NOT NULL)')
        return {r['page']:{'publisher':r['publisher'],'series':r['series'],'run':json.loads(r['run'])} for r in c.execute('SELECT * FROM source_bundle_records')}

def register_source_bundle(page,run):
    with check_conn() as c:
        c.execute('CREATE TABLE IF NOT EXISTS source_bundle_records(page TEXT PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL,run TEXT NOT NULL)')
        c.execute('INSERT OR REPLACE INTO source_bundle_records VALUES (?,?,?,?)',(page,run['publisher'],run['series'],json.dumps(run,ensure_ascii=False)))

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
