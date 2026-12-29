from gcd_local import issue_numbers, number_aliases
"""Read-only Grand Comics Database metadata, matched to canonical Comic Vine volumes."""
import datetime as dt,json,os,pathlib,re,sqlite3,time,threading,urllib.request,urllib.parse,urllib.error
import comicvine as cv
BASE=pathlib.Path(__file__).resolve().parent
DB=BASE/'data'/'gcd.sqlite3';TOKEN=BASE/'data'/'gcd.token'
ORIGIN='https://www.comics.org/api/v2/'
LOCK=threading.RLock()
# GCD explicitly describes these five series as publisher-numbering continuations:
# 535->536, 1013->1014, 1204->1205, 1262->1263. One canonical CV volume.
KNOWN={19752:[11289,11295,11294,11292,11293]}
class Temporary(Exception):pass
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**k):raise Temporary('GCD redirected unexpectedly')
OPENER=urllib.request.build_opener(NoRedirect())
def conn():
    c=sqlite3.connect(DB,timeout=10);c.row_factory=sqlite3.Row
    c.executescript("""CREATE TABLE IF NOT EXISTS calls(at INTEGER);CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT);
        CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY,value TEXT,expires INTEGER);
        CREATE TABLE IF NOT EXISTS scans(vid INTEGER PRIMARY KEY,volume TEXT,eras TEXT,era_index INTEGER,next_url TEXT,items TEXT,total INTEGER,state TEXT,retry_at INTEGER,updated INTEGER);""")
    return c
def get_cache(key):
    with conn() as c:
        r=c.execute('SELECT value FROM cache WHERE k=? AND expires>?',(key,int(time.time()))).fetchone()
    return json.loads(r[0]) if r else None
def put_cache(key,value,ttl):
    with conn() as c:c.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',(key,json.dumps(value,ensure_ascii=False),int(time.time())+ttl))
def available():
    with conn() as c:
        now=int(time.time());limit=1900 if TOKEN.is_file() else 28;window=86400 if TOKEN.is_file() else 3600
        pause=c.execute("SELECT v FROM meta WHERE k='pause'").fetchone()
        return (not pause or int(pause[0])<=now) and c.execute('SELECT count(*) FROM calls WHERE at>?',(now-window,)).fetchone()[0]<limit
def request(url):
    u=urllib.parse.urlsplit(url)
    if u.scheme!='https' or u.netloc!='www.comics.org' or u.path not in ('/api/v2/series/','/api/v2/issues/','/api/v2/series-bonds/') or u.fragment:raise Temporary('Invalid GCD request')
    now=int(time.time());token=TOKEN.read_text().strip() if TOKEN.is_file() else None
    with LOCK:
        if not available():raise Temporary('GCD lookup allowance reached')
        with conn() as c:
            c.execute('DELETE FROM calls WHERE at<?',(now-86400,));c.execute('INSERT INTO calls VALUES (?)',(now,))
        headers={'Accept':'application/json','User-Agent':'SillyComicViewer/1.0 (private comic catalog metadata)'}
        if token:headers['Authorization']='Token '+token
        try:
            with OPENER.open(urllib.request.Request(url,headers=headers),timeout=15) as r:
                raw=r.read(3*1024*1024+1)
                if len(raw)>3*1024*1024:raise Temporary('GCD response too large')
                obj=json.loads(raw)
            if not isinstance(obj,dict) or not isinstance(obj.get('results'),list):raise Temporary('Invalid GCD list')
            return obj
        except urllib.error.HTTPError as e:
            if e.code in (401,403,429,503):
                delay=3600 if e.code==429 else 600
                retry=e.headers.get('Retry-After','')
                if retry.isdigit():delay=max(delay,int(retry))
                with conn() as c:c.execute("INSERT OR REPLACE INTO meta VALUES ('pause',?)",(str(now+delay),))
            raise Temporary('GCD temporarily unavailable') from None
        except (urllib.error.URLError,TimeoutError,OSError,ValueError):raise Temporary('GCD temporarily unavailable') from None
def url(path,params):return ORIGIN+path+'/?'+urllib.parse.urlencode(params)
def eras(v):
    vid=int(v['id'])
    if vid in KNOWN:return KNOWN[vid]
    key='series:'+str(vid);old=get_cache(key)
    if old is not None:return old
    d=request(url('series',{'name':v['name'],'year_began':v['start_year'],'language':'en','page_size':200}))
    if d.get('next'):raise Temporary('Ambiguous GCD title')
    result=[x['id'] for x in d['results'] if cv.norm(x.get('name'))==cv.norm(v['name']) and str(x.get('year_began'))==str(v['start_year']) and cv.publisher((x.get('publisher') or {}).get('name'))==cv.publisher(v['publisher']['name']) and x.get('language')=='en' and isinstance(x.get('id'),int)]
    mapped=result if len(result)==1 else []
    put_cache(key,mapped,90*86400 if mapped else 7*86400)
    return mapped
def issue_url(era,extra=None):
    return url('issues',{'series':era,'variant_of':'false','page_size':200,**(extra or {})})
def validate_page(d,era):
    rows=d['results']
    for x in rows:
        if (x.get('series') or {}).get('id')!=era or x.get('variant_of') is not None or not isinstance(x.get('id'),int):raise Temporary('GCD issue identity mismatch')
    next_url=d.get('next')
    if next_url:
        u=urllib.parse.urlsplit(next_url);q=urllib.parse.parse_qs(u.query)
        if u.scheme!='https' or u.netloc!='www.comics.org' or u.path!='/api/v2/issues/' or q.get('series')!=[str(era)] or q.get('variant_of')!=['false']:raise Temporary('Unexpected GCD continuation')
    return rows,next_url
def start(volume):
    vid=volume['id'];mapped=eras(volume)
    if not mapped:return None
    now=int(time.time())
    with conn() as c:
        old=c.execute('SELECT state FROM scans WHERE vid=?',(vid,)).fetchone()
        if not old or old[0]=='complete':
            if get_cache('catalog:'+str(vid)) is None:c.execute('INSERT OR REPLACE INTO scans VALUES (?,?,?,?,?,?,?,?,?,?)',(vid,json.dumps(volume),json.dumps(mapped),0,issue_url(mapped[0]),'[]',int(volume.get('count_of_issues') or 0),'pending',0,now))
    return True
def status(vid):
    cache=get_cache('catalog:'+str(vid))
    if cache is not None:return {'state':'complete','items':cache}
    with conn() as c:r=c.execute('SELECT total,items,state,retry_at FROM scans WHERE vid=?',(vid,)).fetchone()
    if not r or r['state']=='complete':return None
    return {'state':'checking','progress':len(json.loads(r['items'])),'total':r['total'],'provider':'Grand Comics Database','waiting':r['retry_at']>int(time.time()) or not available()}
def pending_ids():
    with conn() as c:return [r[0] for r in c.execute("SELECT vid FROM scans WHERE state='pending'")]
def pending(vid):
    with conn() as c:return c.execute("SELECT 1 FROM scans WHERE vid=? AND state='pending'",(vid,)).fetchone() is not None
def step():
    if not available():return False
    with LOCK:
        with conn() as c:r=c.execute("SELECT * FROM scans WHERE state='pending' AND retry_at<=? ORDER BY updated LIMIT 1",(int(time.time()),)).fetchone()
        if not r:return False
        vid=r['vid'];mapped=json.loads(r['eras']);pos=r['era_index'];items=json.loads(r['items']);now=int(time.time())
        # One official page at a time, following its next URL.
        try:
            d=request(r['next_url']);rows,next_url=validate_page(d,mapped[pos])
            combined=items+rows
            if len({x['id'] for x in combined})!=len(combined):raise Temporary('Duplicate GCD catalog IDs')
            if not next_url:
                pos+=1
                if pos<len(mapped):next_url=issue_url(mapped[pos])
            done=pos==len(mapped)
            with conn() as c:
                c.execute('UPDATE scans SET era_index=?,next_url=?,items=?,state=?,updated=?,retry_at=0 WHERE vid=?',(pos,next_url,json.dumps(combined),'complete' if done else 'pending',now,vid))
                if done:c.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',('catalog:'+str(vid),json.dumps(combined),now+30*86400))
            return True
        except (Temporary,OSError,sqlite3.Error,ValueError,TypeError,KeyError):
            with conn() as c:c.execute('UPDATE scans SET retry_at=? WHERE vid=?',(now+1800,vid))
            return False
def recent(volume,followed_on):
    mapped=eras(volume)
    if not mapped:raise Temporary('No verified GCD crosswalk')
    today=dt.date.today();since=max(dt.date.fromisoformat(followed_on),today-dt.timedelta(days=120))
    key=f'recent:{volume["id"]}:{since}:{today}';old=get_cache(key)
    if old is not None:return old
    # Numbering continuations: only the final publisher era can have recent issues.
    era=mapped[-1];u=issue_url(era,{'key_date__gte':str(since)});items=[]
    for _ in range(5):
        d=request(u);rows,u=validate_page(d,era);items.extend(rows)
        if not u:break
    else:raise Temporary('GCD recent list incomplete')
    out=[{'id':x['id'],'name':x.get('title') or '', 'issue_number':x['number'],'cover_date':x.get('key_date'),'store_date':x.get('on_sale_date'),'source':'GCD'} for x in items]
    put_cache(key,out,86400);return out
def gaps(volume,rows,cached_only=False):
    state=status(volume['id'])
    if state is None:
        if cached_only:return None
        if not start(volume):return None
        state=status(volume['id'])
    if state['state']!='complete':return state
    have=set();unknown=0
    for row in rows:
        ident=cv.identity(row,{})
        if ident:have.add(ident[3])
        else:unknown+=1
    catalog={};unknown_catalog=0;pairs=[]
    for i in state['items']:
        num,legacy=issue_numbers(i.get('number'))
        if not num:unknown_catalog+=1;continue
        if num in catalog:
            unknown_catalog+=1;continue
        catalog[num]=i;pairs.append((num,legacy))
    aliases=number_aliases(pairs,catalog);have={aliases.get(n,n) for n in have}
    expected=int(volume.get('count_of_issues') or 0)
    # A different GCD count is supplemental, not a definitive completed series.
    if expected:unknown_catalog+=abs(expected-len(catalog))
    missing=[dict(number=num,title=x.get('title') or '',date=x.get('key_date'),store_date=x.get('on_sale_date'),source='GCD') for num,x in catalog.items() if num not in have]
    missing.sort(key=lambda i:float(i['number']))
    return dict(state='matched',provider='Grand Comics Database',volume=volume['name'],year=volume['start_year'],catalog_total=len(catalog),owned=len(have&set(catalog)),owned_numbers=sorted(have&set(catalog),key=float),unknown_local=unknown,unknown_catalog=unknown_catalog,number_aliases=aliases,missing=missing,expires=int(time.time())+86400,canonical_count=expected)


def recent_by_gcd_id(era,followed_on):
    today=dt.date.today();since=max(dt.date.fromisoformat(followed_on),today-dt.timedelta(days=120))
    key=f'gcd-recent:{era}:{since}:{today}';old=get_cache(key)
    if old is not None:return old
    u=issue_url(int(era),{'key_date__gte':str(since)});items=[]
    for _ in range(5):
        d=request(u);rows,u=validate_page(d,int(era));items.extend(rows)
        if not u:break
    else:raise Temporary('GCD recent list incomplete')
    out=[{'id':x['id'],'name':x.get('title') or '','issue_number':x['number'],'cover_date':x.get('key_date'),'store_date':x.get('on_sale_date'),'source':'GCD'} for x in items]
    cachekey='gcd-series-recent:'+str(era)
    combined={i['id']:i for i in (get_cache(cachekey) or [])};combined.update({i['id']:i for i in out})
    put_cache(cachekey,list(combined.values()),90*86400)
    put_cache(key,out,86400);return out
