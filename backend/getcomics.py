"""On-demand public GetComics listing lookup. Never opens a download URL."""
import re,time,unicodedata,threading,urllib.parse,urllib.request,urllib.error,pathlib,email.utils,os,json,tempfile
from html.parser import HTMLParser
ORIGIN='https://getcomics.org'
LOCK=threading.Lock(); CACHE={}
FETCH_LOCK=threading.Lock(); PAUSE_LOCK=threading.Lock(); NEXT_FETCH_AT=0.0
FETCH_INTERVAL=2.5
PAUSE_FILE=pathlib.Path(__file__).resolve().parent/'data'/'getcomics-provider-pause.json'
def pause_info():
    try:return json.loads(PAUSE_FILE.read_text())
    except (OSError,ValueError,TypeError):return {}
def pause_until():
    try:return float(pause_info().get('until',0))
    except (ValueError,TypeError):return 0
def should_pause(e):
    headers=e.headers or {}
    return e.code in (429,503) or (e.code==403 and (str(headers.get('cf-mitigated','')).lower()=='challenge' or bool(headers.get('Retry-After'))))

def record_pause(e):
    with PAUSE_LOCK:
        delay=e.headers.get('Retry-After','') if e.headers else ''
        provider=True;now=time.time()
        try:until=now+max(1,int(delay))
        except ValueError:
            try:until=email.utils.parsedate_to_datetime(delay).timestamp()
            except (ValueError,TypeError,OverflowError):until=now+900;provider=False
        until=max(now+1,until,pause_until())
        with tempfile.NamedTemporaryFile('w',dir=PAUSE_FILE.parent,delete=False) as f:
            json.dump({'until':until,'status_code':int(e.code),'recorded_at':now,'provider_retry_after':provider},f);f.flush();os.fsync(f.fileno());name=f.name
        os.replace(name,PAUSE_FILE)

def pause_message():
    d=pause_info();status=d.get('status_code');stamp=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(pause_until()))
    if not status:return 'GetComics returned a temporary error; retry after '+stamp+'.'
    return 'GetComics HTTP '+str(status)+(' · Retry-After until ' if d.get('provider_retry_after') else ' · retry after ')+stamp+'.'
class SourceError(Exception):pass
class ProviderPaused(SourceError):pass
class MissingListing(SourceError):pass
def safe_page(u):
    p=urllib.parse.urlsplit(u)
    return p.scheme=='https' and p.hostname=='getcomics.org' and p.netloc=='getcomics.org' and not p.query and not p.fragment and bool(re.fullmatch(r'/(?:marvel|dc|other-comics)/[a-z0-9%-]+/?',p.path))
def safe_dl(u):
    p=urllib.parse.urlsplit(u)
    if p.scheme!='https' or p.netloc!='getcomics.org' or p.query or p.fragment or len(p.path)>1024 or any(ord(c)<32 for c in u):return False
    if not re.fullmatch(r'/dls//?[A-Za-z0-9_+:=%-][A-Za-z0-9_+:=%/-]*',p.path):return False
    # Encoded source tokens can include literal double slashes. Keep the
    # origin/route strict and reject decoded traversal, controls, or URL delimiters.
    decoded=urllib.parse.unquote(p.path)
    return bool(re.fullmatch(r'/dls//?[A-Za-z0-9_+:=-][A-Za-z0-9_+:=/\-]*',decoded))
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**k):raise SourceError('Source redirected unexpectedly')
OPENER=urllib.request.build_opener(NoRedirect())
def reserve_request(interval=FETCH_INTERVAL):
    # All first-party GetComics HTTP starts share this gate. Metadata keeps
    # its existing spacing; direct transfers keep their two-second gap.
    # A cooldown that starts while waiting always wins.
    if pause_until()>time.time():raise ProviderPaused('GetComics requested a pause')
    global NEXT_FETCH_AT
    with FETCH_LOCK:
        delay=NEXT_FETCH_AT-time.monotonic()
        if delay>0:time.sleep(delay)
        if pause_until()>time.time():raise ProviderPaused('GetComics requested a pause')
        NEXT_FETCH_AT=time.monotonic()+interval

def fetch(url):
    p=urllib.parse.urlsplit(url)
    if p.scheme!='https' or p.netloc!='getcomics.org' or not ((p.path=='/' or re.fullmatch(r'/page/[2-9]\d{0,2}/|/page/1\d{1,2}/',p.path)) and len(urllib.parse.parse_qsl(p.query))==1 and p.query.startswith('s=') or safe_page(url)):raise SourceError('Unexpected source URL')
    reserve_request()
    req=urllib.request.Request(url,headers={'User-Agent':'SillyComicViewer/1.0 (personal library issue listing lookup)','Accept':'text/html'})
    try:
        with OPENER.open(req,timeout=12) as r:
            if 'text/html' not in (r.headers.get('Content-Type') or ''):raise SourceError('Unexpected source response')
            body=r.read(1_500_001)
            if len(body)>1_500_000:raise SourceError('Source page is too large')
            return body.decode('utf-8','replace')
    except urllib.error.HTTPError as e:
        if should_pause(e):record_pause(e)
        if e.code in (404,410):raise MissingListing('Listing not found') from None
        raise SourceError('GetComics unavailable') from None
    except (urllib.error.URLError,TimeoutError,OSError):raise SourceError('GetComics unavailable') from None
def norm(t):return ''.join(c for c in unicodedata.normalize('NFKD',t).casefold() if c.isalnum())
def title_equivalent(a,b):
    return norm(a)==norm(b) or norm(re.sub(r'^the\s+','',str(a),flags=re.I))==norm(re.sub(r'^the\s+','',str(b),flags=re.I))
def title_match(label,title,num,year=None):
    m=re.fullmatch(r'\s*(.*?)\s*#\s*0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d\d)\)\s*',label)
    if not m:return False
    try:return title_equivalent(m[1],title) and float(m[2])==float(num) and (year is None or m[3]==str(year))
    except ValueError:return False
class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.a=None;self.bits=[];self.links=[];self.in_h1=False;self.h1=[];self.pbits=None;self.group=None;self.link_group=None;self.group_links=[]
    def handle_starttag(self,tag,attrs):
        if tag=='a':self.a=dict(attrs).get('href');self.bits=[];self.link_group=self.group
        elif tag=='h1':self.in_h1=True
        elif tag=='p':self.pbits=[]
        elif tag=='h2':self.group=None
    def handle_data(self,d):
        if self.a is not None:self.bits.append(d)
        if self.in_h1:self.h1.append(d)
        if self.pbits is not None:self.pbits.append(d)
    def handle_endtag(self,tag):
        if tag=='a' and self.a is not None:
            label=' '.join(' '.join(self.bits).split());url=urllib.parse.urljoin(ORIGIN,self.a)
            self.links.append((label,url));self.group_links.append((label,url,self.link_group));self.a=None
        elif tag=='h1':self.in_h1=False
        elif tag=='p' and self.pbits is not None:
            text=' '.join(' '.join(self.pbits).split());self.pbits=None
            m=re.search(r'^(.*?)\s+Language\s*:\s*([^|]+)\|',text,re.I)
            y=re.search(r'\bYear\s*:\s*((?:18|19|20)\d{2})\b',text,re.I)
            if m and y:self.group=(m[1].strip(),m[2].strip(),y[1])
def group_identity(group,title,num,year):
    if not group:return None
    heading,language,group_year=group
    if language.casefold()!='english' or group_year!=str(year):return None
    m=re.fullmatch(r'\s*(.*?)\s*#\s*0*(\d+(?:\.\d+)?)\s*(?:\(([^()]+)\))?\s*',heading)
    if not m or not title_equivalent(m[1],title):return None
    try:
        if float(m[2])!=float(num):return None
    except ValueError:return None
    qualifier=(m[3] or '').strip()
    return 'default' if not qualifier or qualifier==str(year) else 'release' if qualifier.casefold() in {'empire','le duch','leduch','kileko','mohawk'} else 'qualified'
def choose_direct(page,title,num,year):
    reds={u for label,u in page.links if label.casefold()=='download now' and safe_dl(u)}
    eligible={u:group_identity(g,title,num,year) for label,u,g in page.group_links if label.casefold()=='download now' and safe_dl(u) and group_identity(g,title,num,year)}
    default={u for u,k in eligible.items() if k=='default'}
    if len(default)==1:return next(iter(default))
    if len(default)>1:return None
    if len(eligible)==1:return next(iter(eligible))
    # Known release-group labels are not different issue identities. Prefer the first exact English release in page order.
    # A verified known release group is sufficient even when the same page
    # also offers another qualified edition. Choose the first exact known group.
    known=[u for u,kind in eligible.items() if kind=='release']
    if known:return known[0]
    # Keep support for single-button listing pages without a variant paragraph.
    if len(reds)==1:
        groups=[g for label,u,g in page.group_links if label.casefold()=='download now' and safe_dl(u)]
        # Some listings have a truncated detail heading such as "2000AD #".
        # The exact issue H1 has already been verified; accept a single button
        # only if the group is unnumbered but the title/language/year agree.
        if all(g is None or (g[1].casefold()=='english' and g[2]==str(year) and title_equivalent(g[0].rstrip(' #'),title)) for g in groups):
            return next(iter(reds))
    return None
def search_titles(title):
    if norm(title)=='2000ad' and title!='2000AD':return ['2000AD',title]
    return [title]
def lookup(title,num,year,publisher,start_year=None,page_hint=None):
    # Image Comics identifies the official full title including the subtitle.
    if norm(publisher) in ("image","imagecomics") and str(start_year)=="2026" and norm(title)=="isawspawn":
        title="I Saw Spawn - A Twisted Christmas Tale"
    key=(norm(title),str(num),str(year),norm(publisher),str(start_year))
    now=time.time()
    with LOCK:
        cached=CACHE.get(key)
        if cached and cached[0]>now:return cached[1]
        if pause_until()>now:return {'state':'temporary','message':pause_message()}
        try:
            paths={'marvel':'/marvel/','marvelcomics':'/marvel/','dc':'/dc/','dccomics':'/dc/'}
            required=paths.get(norm(publisher),'/other-comics/')
            matches={}
            # An already verified listing route avoids re-searching. Fetch only
            # the exact same-origin page and still verify title, issue and year.
            if year and page_hint and safe_page(page_hint) and urllib.parse.urlsplit(page_hint).path.startswith(required):
                try:
                    q=Page();q.feed(fetch(page_hint))
                except MissingListing:q=None
                if q and title_match(' '.join(' '.join(q.h1).split()),title,num,year):
                    direct=choose_direct(q,title,num,year)
                    if direct:
                        result={'state':'matched','page':page_hint,'direct':direct,'year':str(year)}
                        CACHE[key]=(now+3600,result);return result
                    return {'state':'unavailable','page':page_hint,'message':'Exact issue found, but no unambiguous English edition with a direct Download Now link.'}
            # A missing issue date is not the volume's first publication year.
            # Search by exact title/number, then recover the listing's year only
            # when there is one unambiguous result and it is within the run.
            search_queries=[]
            for search_title in search_titles(title):
                if year is not None:search_queries.append(f'{search_title} {num} {year}')
                search_queries.append(f'{search_title} {num}')
            for term in dict.fromkeys(search_queries):
                query=urllib.parse.urlencode({'s':term})
                p=Page();p.feed(fetch(ORIGIN+'/?'+query))
                for label,url in p.links:
                    if not (title_match(label,title,num,year) and safe_page(url) and urllib.parse.urlsplit(url).path.startswith(required)):continue
                    m=re.search(r'\(((?:18|19|20)\d{2})\)\s*$',label)
                    listing_year=int(m[1]) if m else 0
                    if listing_year<1800 or listing_year>time.gmtime().tm_year:continue
                    if start_year and listing_year<int(start_year)-1:continue
                    matches[url]=str(listing_year)
                if matches:break
            if len(matches)!=1:
                result={'state':'unmatched' if not matches else 'ambiguous','message':'No standalone exact issue listing found on GetComics.' if not matches else 'Multiple exact listings found; no download queued.'}
            else:
                url,listing_year=next(iter(matches.items()));q=Page();q.feed(fetch(url))
                if not title_match(' '.join(' '.join(q.h1).split()),title,num,listing_year):raise SourceError('Issue listing did not match')
                direct=choose_direct(q,title,num,listing_year)
                if not direct:result={'state':'unavailable','page':url,'message':'Exact issue found, but no unambiguous English edition with a direct Download Now link.'}
                else:result={'state':'matched','page':url,'direct':direct,'year':listing_year}
        except (SourceError,ValueError):result={'state':'temporary','message':pause_message() if pause_until()>time.time() else 'GetComics could not be checked. Try again later.'}
        if result['state']=='matched':CACHE[key]=(now+3600,result)
        if len(CACHE)>512:
            for k in list(CACHE)[:128]:CACHE.pop(k,None)
        return result

