"""Comic Vine lookup for private, on-demand issue metadata. Never uploads files."""
import json, os, pathlib, re, sqlite3, threading, time, unicodedata, datetime
from contextlib import contextmanager
from functools import wraps
import urllib.request, urllib.parse, urllib.error
from html.parser import HTMLParser

BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'
KEY=DATA/'comicvine.key'
BACKUP_KEY=DATA/'comicvine.backup.key'
CACHE=DATA/'comicvine.sqlite3'
ORIGIN='https://comicvine.gamespot.com/api/'
# Keep an aggregate rolling budget below the 200-per-resource limit
# documented by other Comic Vine clients. Never rotate keys to bypass limits.
HOUR_LIMIT=180
# Reserve one third of the shared allowance for explicitly requested metadata.
BACKGROUND_LIMIT=120
# Historical sweeps leave headroom for new Discover entries.
HISTORICAL_LIMIT=36
AUTO_LIBRARY_LIMIT=72
HISTORICAL_WORKERS={"comicvine-coverage","large-series-metadata"}
REQUEST_CONTEXT=threading.local()
@contextmanager
def background_requests(enabled=True):
    previous=getattr(REQUEST_CONTEXT,'background',False)
    REQUEST_CONTEXT.background=enabled or previous
    try:yield
    finally:REQUEST_CONTEXT.background=previous

def run_background(fn,*args):
    with background_requests():return fn(*args)

def request_limit():
    if not getattr(REQUEST_CONTEXT,'background',False):return HOUR_LIMIT
    worker=threading.current_thread().name
    if worker in HISTORICAL_WORKERS:return HISTORICAL_LIMIT
    if worker=='series-page-metadata':return AUTO_LIBRARY_LIMIT
    return BACKGROUND_LIMIT
MIN_REQUEST_INTERVAL=2.5
PACE_LOCK=threading.Lock()
LAST_REQUEST_START=0.0
LAST_SUCCESS_RECORD={}
LOCK=threading.Lock()
class Temporary(Exception):pass
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        raise Temporary('Unexpected provider redirect')
OPENER=urllib.request.build_opener(NoRedirect())
def connection():
    c=sqlite3.connect(CACHE,timeout=5)
    c.execute('CREATE TABLE IF NOT EXISTS cached (kind TEXT, key TEXT, value TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(kind,key))')
    c.execute('CREATE TABLE IF NOT EXISTS calls (at INTEGER NOT NULL)')
    c.execute('CREATE INDEX IF NOT EXISTS calls_at ON calls(at)')
    c.execute('CREATE TABLE IF NOT EXISTS call_routes (at INTEGER NOT NULL,scope TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS call_work (at INTEGER NOT NULL,worker TEXT NOT NULL,endpoint TEXT NOT NULL)')
    c.execute('CREATE INDEX IF NOT EXISTS call_work_at ON call_work(at)')
    c.execute('CREATE TABLE IF NOT EXISTS large_scan_scope (vid INTEGER PRIMARY KEY,publisher TEXT NOT NULL)')
    c.execute("CREATE TABLE IF NOT EXISTS large_scan (vid INTEGER PRIMARY KEY,total INTEGER NOT NULL,items TEXT NOT NULL,state TEXT NOT NULL,updated INTEGER NOT NULL,retry_at INTEGER NOT NULL)")
    c.commit()
    return c
def cache_get(kind,key):
    with connection() as c:
        row=c.execute('SELECT value FROM cached WHERE kind=? AND key=? AND expires>?',(kind,key,int(time.time()))).fetchone()
        return json.loads(row[0]) if row else None
def cache_put(kind,key,value,duration):
    with connection() as c:
        c.execute('INSERT OR REPLACE INTO cached VALUES (?,?,?,?)',(kind,key,json.dumps(value,ensure_ascii=False),int(time.time())+duration))
        c.execute('DELETE FROM cached WHERE expires<?',(int(time.time())-86400,))
DISCOVERY_WORKERS={'new-series-discovery','release-series-counts','bundle-catalog-preflight','discover-cv-covers'}
def discovery_request(fn):
    @wraps(fn)
    def wrapped(*args,**kwargs):
        previous=getattr(REQUEST_CONTEXT,'discovery',False)
        REQUEST_CONTEXT.discovery=True
        try:return fn(*args,**kwargs)
        finally:REQUEST_CONTEXT.discovery=previous
    return wrapped

def request_key():
    explicit=getattr(REQUEST_CONTEXT,'key_test_scope',None)
    if explicit:return (BACKUP_KEY,'discovery') if explicit=='discovery' else (KEY,'primary')
    discover=getattr(REQUEST_CONTEXT,'discovery',False) or threading.current_thread().name in DISCOVERY_WORKERS
    if discover and BACKUP_KEY.is_file() and os.environ.get('COMICS_TEST_MANUAL_ONLY')!='1':return BACKUP_KEY,'discovery'
    return KEY,'primary'

def request(endpoint,params,publisher_name=None):
    if endpoint not in ('search','issues','volumes') and not re.fullmatch(r'issue/4000-\d+',endpoint):
        raise ValueError('Unsupported provider route')
    # Optional fixed workload routing, never rotate on errors or throttling.
    path,scope=request_key()
    if not path.is_file():raise Temporary('Comic Vine key missing')
    key=path.read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9]{24,100}',key):raise Temporary('Comic Vine key invalid')
    key_stamp=path.stat().st_mtime_ns
    global LAST_REQUEST_START
    # Every network request shares pacing, including background and manual work.
    with PACE_LOCK:
        wait=MIN_REQUEST_INTERVAL-(time.monotonic()-LAST_REQUEST_START)
        if wait>0:time.sleep(wait)
        LAST_REQUEST_START=time.monotonic()
    now=int(time.time())
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('DELETE FROM calls WHERE at<?',(now-3600,))
        c.execute('DELETE FROM call_routes WHERE at<?',(now-86400,))
        c.execute('DELETE FROM call_work WHERE at<?',(now-86400,))
        if c.execute('SELECT count(*) FROM calls').fetchone()[0]>=request_limit():
            raise Temporary('Comic Vine lookup budget reached')
        if cache_get('provider','pause') or cache_get('provider','auth-'+scope):raise Temporary('Comic Vine temporarily unavailable')
        c.execute('INSERT INTO calls VALUES (?)',(now,))
        c.execute('INSERT INTO call_routes VALUES (?,?)',(now,scope))
        worker=threading.current_thread().name if getattr(REQUEST_CONTEXT,'background',False) else 'interactive'
        c.execute('INSERT INTO call_work VALUES (?,?,?)',(now,worker,endpoint.split('/')[0]))
    u=ORIGIN+endpoint+'/?'+urllib.parse.urlencode(dict(params,api_key=key,format='json'))
    try:
        req=urllib.request.Request(u,headers={'User-Agent':'SillyComicViewer/1.0 (personal library metadata)','Accept':'application/json'})
        with OPENER.open(req,timeout=12) as r:
            raw=r.read(2*1024*1024+1)
            if len(raw)>2*1024*1024:raise Temporary('Comic Vine response too large')
            d=json.loads(raw)
        if d.get('status_code')!=1:
            cache_put('provider','pause',True,300)
            raise Temporary('Comic Vine API unavailable')
        if LAST_SUCCESS_RECORD.get(scope,(0,0))[0]!=key_stamp or now-LAST_SUCCESS_RECORD.get(scope,(0,0))[1]>300:
            try:
                cache_put('provider','connected-'+scope,{'key_stamp':key_stamp,'at':now},365*86400)
                LAST_SUCCESS_RECORD[scope]=(key_stamp,now)
            except (OSError,sqlite3.Error):pass
        return d
    except urllib.error.HTTPError as e:
        if e.code==401:cache_put('provider','auth-'+scope,True,3600)
        elif e.code in (403,429,503):
            pause=1800 if e.code==429 else 300
            retry=e.headers.get('Retry-After') if e.headers else None
            if retry:
                try:pause=max(pause,int(retry))
                except ValueError:
                    try:
                        import email.utils
                        pause=max(pause,int(email.utils.parsedate_to_datetime(retry).timestamp()-time.time()))
                    except (ValueError,TypeError,OverflowError):pass
            cache_put('provider','pause',True,pause)
        raise Temporary('Comic Vine unavailable') from None
    except (urllib.error.URLError,TimeoutError,OSError,ValueError):
        raise Temporary('Comic Vine unavailable') from None

def connection_status(scope='primary'):
    path=BACKUP_KEY if scope=='discovery' else KEY
    if not path.is_file():return 'not-configured'
    if cache_get('provider','auth-'+scope):return 'unavailable'
    if cache_get('provider','pause'):return 'temporarily-unavailable'
    confirmed=cache_get('provider','connected-'+scope)
    if scope=='discovery' and not confirmed:confirmed=cache_get('provider','connected-marvel')
    if isinstance(confirmed,dict) and confirmed.get('key_stamp')==path.stat().st_mtime_ns:return 'connected'
    return 'configured'

def norm(v):
    v=unicodedata.normalize('NFKD',str(v or '')).casefold()
    return ''.join(c for c in v if c.isalnum())
def series_aliases(title):
    title=str(title or '')
    values=[title,re.sub(r'\s*&\s*',' and ',title),re.sub(r'\band\b','&',title,flags=re.I)]
    return list(dict.fromkeys(values))
def title_key(title):
    return norm(re.sub(r'\s*&\s*',' and ',str(title or '')))
def volume_search(title,pub=None,cached_only=False):
    # Cache aliases independently: a negative exact spelling must not
    # suppress a different provider spelling or a newly indexed release.
    for alias in series_aliases(title):
        key=norm(alias)
        values=cache_get('volume-search',key)
        if values:
            matches=[v for v in values if title_key(v.get('name'))==title_key(title)]
            if matches:return matches
        if cached_only or cache_get('volume-search-negative-v2',key):continue
        r=request('search',{'resources':'volume','query':alias,'limit':50,'field_list':'id,name,start_year,publisher,count_of_issues,site_detail_url'},publisher_name=pub)
        matches=[v for v in r.get('results',[]) if isinstance(v,dict) and title_key(v.get('name'))==title_key(title) and isinstance(v.get('id'),int) and isinstance(v.get('publisher'),dict)]
        if matches:
            cache_put('volume-search',key,matches,7*86400)
            return matches
        cache_put('volume-search-negative-v2',key,True,6*3600)
    return None if cached_only else []
def publisher(v):
    n=norm(v)
    return {'badbugmidnight':'badbugmedia','westernpublishing':'western','antarticpress':'antarcticpress','actionlab':'actionlabcomics','londonnight':'londonnightstudios','aammarkosia':'markosiapublishing','marvelcomics':'marvel','malibugraphics':'malibu','malibucomics':'malibu','dc':'dccomics','imagecomics':'image','darkhorse':'darkhorsecomics','boomstudios':'boomstudios','dynamite':'dynamiteentertainment','madcave':'madcavestudios','idw':'idwpublishing','titan':'titancomics','archie':'archiecomics','boom':'boomstudios'}.get(n,n)
def clean_series(s):
    s=str(s or '').strip()
    years=re.findall(r'\(((?:18|19|20)\d{2})(?:\s*[-–]\s*(?:18|19|20)\d{2})?\)',s)
    year=int(years[-1]) if years else None
    s=re.sub(r'\s*\(((?:18|19|20)\d{2})(?:\s*[-–]\s*(?:18|19|20)\d{2})?\)\s*$','',s)
    s=re.sub(r'\s+v(?:ol(?:ume)?\.?)?\s*0*\d+\s*$','',s,flags=re.I)
    return s.strip(' -_'),year
def number(v):
    if str(v or '').strip() in ('1/2','½'):return '0.5'
    m=re.fullmatch(r'0*(\d+)(?:\.(\d+))?',str(v or '').strip())
    if not m:return None
    return str(int(m[1]))+('.'+m[2].rstrip('0') if m[2] and m[2].rstrip('0') else '')
def identity(row,meta):
    s,sy=clean_series(meta.get('series') or row['series'])
    if not sy:
        _,sy=clean_series(row['series'])
    if not sy:
        v=str(meta.get('volume') or '')
        if re.fullmatch(r'(?:18|19|20)\d{2}',v):sy=int(v)
    pub=publisher(row.get('publisher'))
    t=row['title']
    # Do not match collected editions, issue ranges, covers/extras, or generic folders.
    if not s or len(s)>150 or pub in ('extras','doubles','unknown','unorganized') or norm(s) in ('relatedmaterial','extras','unknown'):
        return None
    if re.search(r'(?i)\b(?:issues?|#)\s*0*\d+\s*[-–]\s*0*\d+|(?:\b(?:tpb|omnibus|compendium|complete collection|cover gallery|preview|ashcan)\b)',t):
        return None
    n=number(meta.get('issue_number'))
    if not n:
        m=re.search(r'(?i)(?:\bissue\s*|#)\s*(\d+(?:\.\d+)?)(?![\d.]|[A-Za-z])',t)
        if m:n=number(m[1])
    if not n:
        # A plain trailing issue number must occur after the series title, never
        # be the number inside the series name or a leading volume number.
        z=re.sub(r'\s*[\[(](?:(?:18|19|20)\d{2}|\d{1,2}[-/](?:18|19|20)\d{2})(?:[^\])]{0,14})[\])].*$','',t)
        z=re.sub(r'\s*\([^)]*\)\s*$','',z)
        m=re.search(r'(?:\s|_)(\d{1,5}(?:\.\d+)?)\s*$',z)
        if m and norm(z[:m.start()]).startswith(norm(s)) and norm(z)!=norm(s) and not (len(m[1])==4 and 1800<=int(m[1])<=2100 if m[1].isdigit() else False):
            n=number(m[1])
    if not n:return None
    y=str(meta.get('year') or '')
    iy=int(y) if re.fullmatch(r'(?:18|19|20)\d{2}',y) else None
    if not iy and row.get('year') and row['year']!=sy:iy=int(row['year'])
    return s,pub,sy,n,iy
class Text(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.bits=[];self.skip=0
    def handle_starttag(self,t,a):
        if t in ('script','style'):self.skip+=1
        elif t in ('p','br','div','li','h2','h3','h4'):self.bits.append('\n')
    def handle_endtag(self,t):
        if t in ('script','style'):self.skip=max(0,self.skip-1)
        elif t in ('p','div','li','h2','h3','h4'):self.bits.append('\n')
    def handle_data(self,s):
        if not self.skip:self.bits.append(s)
def summary(v):
    if not isinstance(v,str) or not v:return ''
    p=Text();p.feed(v[:25000]);s='\n\n'.join(' '.join(x.split()) for x in ''.join(p.bits).splitlines() if x.strip())
    return s[:2400].strip()
def source_url(v,ident):
    try:
        p=urllib.parse.urlsplit(str(v or ''))
        if p.scheme=='https' and p.netloc=='comicvine.gamespot.com' and re.fullmatch(r'/[^/]+/4000-'+str(ident)+r'/?',p.path) and not (p.query or p.fragment):
            return urllib.parse.urlunsplit(p)
    except ValueError:pass
    return 'https://comicvine.gamespot.com/4000-'+str(ident)+'/'
def filtered_issue(vid,n,pub=None):
    key=f'{vid}:{n}'
    cached=cache_get('issue',key)
    if cached is not None:return cached
    query=request('issues',{'filter':f'volume:{vid},issue_number:{n}','field_list':'id,name,issue_number,volume,cover_date,description,site_detail_url','limit':20},publisher_name=pub)
    results=[v for v in query.get('results',[]) if isinstance(v,dict) and number(v.get('issue_number'))==n and v.get('volume',{}).get('id')==vid]
    if query.get('number_of_total_results',0)>20:return []
    cache_put('issue',key,results,90*86400 if results else 7*86400)
    return results
def match(row,meta):
    if not KEY.is_file():return {'state':'unconfigured'}
    ident=identity(row,meta)
    if not ident:return {'state':'unmatched'}
    s,pub,sy,n,iy=ident
    key=json.dumps([norm(s),pub,sy,n,iy],separators=(',',':'))
    old=cache_get('match',key)
    if old is not None:return old
    # Serialize only external lookup work; the local reader and covers do not wait.
    if not LOCK.acquire(timeout=18):return {'state':'temporary'}
    try:
        old=cache_get('match',key)
        if old is not None:return old
        querykey=norm(s);volumes=cache_get('volume-search',querykey)
        if volumes is None:
            resp=request('search',{'resources':'volume','query':s,'limit':50,'field_list':'id,name,start_year,publisher,count_of_issues'},publisher_name=pub)
            volumes=[x for x in resp.get('results',[]) if isinstance(x,dict) and norm(x.get('name'))==norm(s) and isinstance(x.get('id'),int) and isinstance(x.get('publisher'),dict)]
            cache_put('volume-search',querykey,volumes,90*86400 if volumes else 7*86400)
        candidates=[v for v in volumes if publisher(v['publisher'].get('name'))==pub]
        if sy:candidates=[v for v in candidates if str(v.get('start_year'))==str(sy)]
        elif iy:candidates=[v for v in candidates if str(v.get('start_year','')).isdigit() and int(v['start_year'])<=iy]
        if not candidates or len(candidates)>3 or (len(candidates)>1 and not iy and not sy):
            result={'state':'unmatched'}
        else:
            matches=[]
            for v in candidates:
                for issue in filtered_issue(v['id'],n,pub):
                    date=str(issue.get('cover_date') or '')
                    if iy and not date.startswith(str(iy)+'-'):continue
                    # Multiple exact hits remain ambiguous rather than guessed.
                    matches.append(issue)
            if len(matches)!=1 or not isinstance(matches[0].get('id'),int):
                result={'state':'unmatched'}
            else:
                i=matches[0];desc=summary(i.get('description'))
                result={'state':'matched','metadata':{'summary':desc,'issue_title':str(i.get('name') or '')[:300],'issue_number':n,'source':'Comic Vine','source_url':source_url(i.get('site_detail_url'),i['id']),'cover_date':i.get('cover_date'),'comicvine_id':i['id']}}
        cache_put('match',key,result,180*86400 if result.get('state')=='matched' else 7*86400)
        return result
    except (Temporary,OSError,sqlite3.Error,ValueError):
        return {'state':'temporary'}
    finally:LOCK.release()



def volume_resolution_key(pub,series):
    return publisher(pub)+':'+norm(series)

def resolve_owned_volume(rows,candidates,cached_only=False):
    """Disambiguate same-title publisher runs using real owned issue dates.
    Never guess the volume start year from the latest downloaded issue year.
    """
    if not rows or not candidates:return None
    pub=publisher(rows[0]['publisher']);key=volume_resolution_key(pub,rows[0]['series'])
    anchors=[]
    for row in rows:
        ident=identity(row,{})
        year=ident[4] if ident else None
        if not year and ident and not ident[2]:
            try:year=int(row.get('year') or 0)
            except (TypeError,ValueError):year=None
        if ident and year and 1800<=year<=2100:anchors.append((ident[3],str(year)))
    anchors=sorted(set(anchors),key=lambda a:(int(a[1]),float(a[0])),reverse=True)[:2]
    if not anchors:return None
    saved=cache_get('series-volume-resolution',key)
    if isinstance(saved,dict) and any(list(a) in saved.get('anchors',[]) for a in anchors):
        matched=[v for v in candidates if v['id']==saved.get('id')]
        if len(matched)==1:return matched[0]
    survivors=list(candidates)
    for num,year in anchors:
        matches=[];unknown=False
        for v in survivors:
            vid=v['id'];issues=cache_get('series-issues',str(vid))
            if issues is None:
                ck=f'{vid}:{num}:{year}'
                issues=cache_get('volume-issue-anchor',ck)
                if issues is None:
                    if cached_only:unknown=True;continue
                    r=request('issues',{'filter':f'volume:{vid},issue_number:{num}','field_list':'id,name,issue_number,cover_date,store_date,volume','limit':25},publisher_name=pub)
                    issues=r.get('results')
                    if not isinstance(issues,list) or int(r.get('number_of_total_results',0))>25:unknown=True;continue
                    cache_put('volume-issue-anchor',ck,issues,7*86400)
            if any(i.get('volume',{}).get('id')==vid and number(i.get('issue_number'))==num and year in (str(i.get('cover_date') or '')[:4],str(i.get('store_date') or '')[:4]) for i in issues):
                matches.append(v)
        if unknown:return None
        if not matches:return None
        survivors=matches
    if len(survivors)==1:
        if not cached_only:cache_put('series-volume-resolution',key,{'id':survivors[0]['id'],'anchors':[list(a) for a in anchors]},90*86400)
        return survivors[0]
    return None

def historical_catalog_ttl(volume,issues):
    # Only a complete, dated historical catalog qualifies for longer caching.
    if not issues or len(issues)!=int(volume.get('count_of_issues') or 0):return 86400
    dates=[]
    for i in issues:
        found=[]
        for k in ('cover_date','store_date'):
            try:found.append(datetime.date.fromisoformat(str(i.get(k) or '')))
            except ValueError:pass
        if not found:return 86400
        dates.extend(found)
    return 30*86400 if max(dates)<datetime.date.today()-datetime.timedelta(days=730) else 86400

def series_gaps(rows,cached_only=False,volume=None):
    if not rows and not volume:return {'state':'unchecked'}
    if not KEY.is_file():return {'state':'unconfigured'}
    s,sy=clean_series(rows[0]['series']) if rows else (volume['name'],int(volume['start_year']));pub=publisher(rows[0]['publisher'] if rows else volume['publisher']['name'])
    if not s or len(s)>150 or pub in ('extras','doubles','unknown','unorganized'):
        return {'state':'unmatched'}
    if not cached_only and not LOCK.acquire(timeout=18):return {'state':'temporary'}
    try:
        volumes=[volume] if volume else volume_search(s,pub,cached_only)
        if volumes is None:return {'state':'unchecked'}
        candidates=[v for v in volumes if publisher(v['publisher'].get('name'))==pub and (not sy or str(v.get('start_year'))==str(sy))]
        if len(candidates)!=1:
            resolved=resolve_owned_volume(rows,candidates,cached_only) if len(candidates)>1 and not volume else None
            if not resolved:return {'state':'unchecked' if cached_only and candidates else 'unmatched'}
            candidates=[resolved]
        v=candidates[0];vid=v['id'];issues=cache_get('series-issues',str(vid))
        if issues is None and int(v.get('count_of_issues') or 0)>500:
            if cached_only:
                with connection() as c:scan=c.execute("SELECT total,items,state FROM large_scan WHERE vid=?",(vid,)).fetchone()
                if scan and scan[2]=='pending':return {'state':'checking','progress':len(json.loads(scan[1])),'total':scan[0]}
                return {'state':'too_large'}
            return start_large_scan(v)
        if issues is None:
            if cached_only:return {'state':'unchecked'}
            issues=[];offset=0;total=None
            while True:
                r=request('issues',{'filter':f'volume:{vid}','field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100,'offset':offset,'sort':'issue_number:asc'},publisher_name=pub)
                total=int(r.get('number_of_total_results',0))
                if total>500:
                    if cached_only:return {'state':'too_large'}
                    return start_large_scan(v,total)
                items=r.get('results',[])
                if not isinstance(items,list):return {'state':'temporary'}
                if not items and offset<total:return {'state':'temporary'}
                for i in items:
                    if not isinstance(i,dict) or i.get('volume',{}).get('id')!=vid:return {'state':'temporary'}
                    issues.append(i)
                offset+=len(items)
                if offset>=total:break
            if len(issues)!=total or len({i.get('id') for i in issues})!=total:return {'state':'temporary'}
            cache_put('series-issues',str(vid),issues,historical_catalog_ttl(v,issues))
        have=set();unknown=0
        for row in rows:
            ident=identity(row,{})
            if ident and ident[0] and norm(ident[0])==norm(s):have.add(ident[3])
            else:unknown+=1
        missing=[];catalog=set();unknown_catalog=0
        for i in issues:
            n=number(i.get('issue_number'))
            if not n:unknown_catalog+=1;continue
            if n in catalog:continue
            catalog.add(n)
            if n not in have:missing.append({'number':n,'title':str(i.get('name') or '')[:200],'date':i.get('cover_date'),'store_date':i.get('store_date'),'source_url':source_url(i.get('site_detail_url'),i['id'])})
        missing.sort(key=lambda i:float(i['number']))
        with connection() as c:expires=c.execute("SELECT expires FROM cached WHERE kind='series-issues' AND key=?",(str(vid),)).fetchone()
        return {'expires':expires[0] if expires else int(time.time()),'state':'matched','provider':'Comic Vine','volume':str(v.get('name') or s),'year':v.get('start_year'),'catalog_total':len(catalog),'owned':len(have&catalog),'owned_numbers':sorted(have&catalog,key=float),'unknown_local':unknown,'unknown_catalog':unknown_catalog,'missing':missing}
    except (Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):return {'state':'temporary'}
    finally:
        if not cached_only:LOCK.release()


def exact_volume(series,pub):
    name,year=clean_series(series)
    if not name or not year:return None
    key=norm(name)
    if not LOCK.acquire(timeout=18):raise Temporary('Comic Vine busy')
    try:
        volumes=volume_search(name,pub) or []
        matches=[v for v in volumes if publisher(v['publisher'].get('name'))==publisher(pub) and str(v.get('start_year'))==str(year)]
        return matches[0] if len(matches)==1 else None
    finally:LOCK.release()
def recent_follow_issues(volume,followed_on):
    # A bounded release window rather than reading the full volume (e.g. 2000 AD).
    today=datetime.date.today();follow=datetime.date.fromisoformat(followed_on)
    recent=max(follow,today-datetime.timedelta(days=120))
    earliest=recent-datetime.timedelta(days=45);latest=today+datetime.timedelta(days=120)
    vid=volume['id'];key=f'{vid}:{earliest}:{today}'
    if not LOCK.acquire(timeout=18):raise Temporary('Comic Vine busy')
    try:
        cached=cache_get('recent-follow-issues',key)
        if cached is not None:return cached
        items=[];offset=0
        for _ in range(5):
            r=request('issues',{'filter':f'volume:{vid},cover_date:{earliest}|{latest}','field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100,'offset':offset,'sort':'cover_date:asc'},publisher_name=volume['publisher']['name'])
            rows=r.get('results',[]);total=int(r.get('number_of_total_results',0))
            if not isinstance(rows,list) or (not rows and offset<total):raise Temporary('Incomplete recent issue list')
            if any((i.get('volume') or {}).get('id')!=vid for i in rows):raise Temporary('Issue volume mismatch')
            items.extend(rows);offset+=len(rows)
            if offset>=total:break
        else:raise Temporary('Recent issue list exceeded limits')
        if len(items)!=total or len({i['id'] for i in items})!=total:raise Temporary('Incomplete recent issue list')
        cache_put('recent-follow-issues',key,items,86400)
        # Keep an already checked historical volume current without repeating its pages.
        with connection() as c:
            old=c.execute("SELECT value,expires FROM cached WHERE kind='series-issues' AND key=? AND expires>?",(str(vid),int(time.time()))).fetchone()
            if old:
                combined={i['id']:i for i in json.loads(old[0])};combined.update({i['id']:i for i in items})
                c.execute("UPDATE cached SET value=? WHERE kind='series-issues' AND key=?",(json.dumps(list(combined.values())),str(vid)))
        return items
    finally:LOCK.release()


def start_large_scan(volume,total=None):
    vid=volume['id'];total=int(total or volume.get('count_of_issues') or 0)
    if total>10000:return {'state':'too_large'}
    now=int(time.time())
    with connection() as c:
        c.execute('INSERT OR REPLACE INTO large_scan_scope VALUES (?,?)',(vid,volume['publisher']['name']))
        row=c.execute('SELECT total,items,state,retry_at FROM large_scan WHERE vid=?',(vid,)).fetchone()
        if row is None or row[2]=='complete':
            c.execute('INSERT OR REPLACE INTO large_scan VALUES (?,?,?,?,?,?)',(vid,total,'[]','pending',now,0));done=0
        else:
            total,items,state,retry=row;done=len(json.loads(items))
    return {'state':'checking','progress':done,'total':total}
def large_scan_step(skip=()):
    now=int(time.time())
    if not LOCK.acquire(timeout=1):return False
    try:
        with connection() as c:
            used=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
            row=c.execute("SELECT vid,total,items FROM large_scan WHERE state='pending' AND retry_at<=?"+(' AND vid NOT IN ('+','.join('?' for _ in skip)+')' if skip else '')+" ORDER BY updated LIMIT 1",(now,*skip)).fetchone()
        if used>=HISTORICAL_LIMIT or not row or cache_get('provider','pause'):return False
        vid,total,raw=row;items=json.loads(raw);offset=len(items)
        with connection() as c:scope=c.execute('SELECT publisher FROM large_scan_scope WHERE vid=?',(vid,)).fetchone()
        pub=scope[0] if scope else None
        try:
            r=request('issues',{'filter':f'volume:{vid}','field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100,'offset':offset,'sort':'id:asc'},publisher_name=pub)
            new_total=int(r.get('number_of_total_results',0));batch=r.get('results',[])
            if new_total>10000 or new_total<offset or not isinstance(batch,list) or (not batch and offset<new_total):raise Temporary('Provider pagination changed')
            if any((i.get('volume') or {}).get('id')!=vid or not isinstance(i.get('id'),int) for i in batch):raise Temporary('Volume mismatch')
            all_items=items+batch
            if len({i['id'] for i in all_items})!=len(all_items) or len(all_items)>new_total:raise Temporary('Provider pagination changed')
            finished=len(all_items)==new_total
            with connection() as c:
                c.execute("UPDATE large_scan SET total=?,items=?,state=?,updated=?,retry_at=0 WHERE vid=?",(new_total,json.dumps(all_items), 'complete' if finished else 'pending',now,vid))
                if finished:c.execute("INSERT OR REPLACE INTO cached VALUES (?,?,?,?)",('series-issues',str(vid),json.dumps(all_items),now+30*86400))
            return True
        except (Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):
            with connection() as c:c.execute('UPDATE large_scan SET retry_at=? WHERE vid=?',(now+1800,vid))
            return False
    finally:LOCK.release()
