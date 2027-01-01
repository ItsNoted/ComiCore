#!/usr/bin/env python3
"""Read-only LAN comic index and page API. Never extracts archives to disk."""
import os, re, sys, io, json, time, sqlite3, hashlib, pathlib, mimetypes, subprocess, selectors, threading, functools, tempfile, ipaddress, tarfile, zipfile, urllib.parse, logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image, ImageOps, UnidentifiedImageError
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
import shutil,itertools,queue,contextvars
import comicvine
import setup_auth
import downloads
import nzb
import nzb_auto
import getcomics
import new_series
import gcd_provider
import gcd_local
import source_releases
import release_notifications
import discover_cv_covers
import library_health
import bundle_import
import catalog_snapshot
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'; DATA.mkdir(mode=0o700,exist_ok=True)
CONFIG_FILE=DATA/'server-config.json'
CONFIG=json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.is_file() else {}
def setting(name,default):
    return os.environ.get('COMICS_'+name.upper(),CONFIG.get(name,default))
# A local-only background bundle policy preserves provider quota for explicit requests.
BUNDLE_BACKGROUND_CV=str(setting('bundle_background_cv','0')).lower() not in ('0','false','off')
BUNDLE_METADATA_LOCK=threading.Lock()
if not BUNDLE_BACKGROUND_CV:
    # The normal pool can saturate with already-owned or processed packs.
    # Expand the historical pool only for the local-only replenishment mode.
    source_releases.RECENT_BUNDLE_MAX=1000
    source_releases.RECENT_BUNDLE_MAX_PAGES=960
ROOT=pathlib.Path(setting('root','/comics')).resolve()
DB=DATA/'archive.sqlite3'; COVERS=DATA/'covers'; COVERS.mkdir(mode=0o700,exist_ok=True)
DIST=BASE/'dist'; COVERAGE_DB=DATA/'series-coverage.sqlite3'
SCAN_STATE={'state':'starting','current':None,'next_at':None}; SCAN_BACKGROUND_LIMIT=comicvine.BACKGROUND_LIMIT; SCAN_INTERVAL=5
SCAN_WHERE="s.file_count>0 AND lower(s.publisher) NOT IN ('extras','doubles','unknown','unorganized','#dubs','#unorganized')"
HOST=str(setting('host','127.0.0.1')); PORT=int(setting('port',18872))
EXT={'.cbz','.cbr','.cb7','.cbt','.pdf'}; IMAGES={'.jpg','.jpeg','.png','.webp','.gif','.bmp','.avif'}
LAN=ipaddress.ip_network(setting('lan','127.0.0.0/8'))
TAIL_HOST=str(setting('tail_host',''))
TAIL_NET=ipaddress.ip_network(setting('tail_net','100.64.0.0/10'))
MAX_PAGE=40*1024*1024
Image.MAX_IMAGE_PIXELS=45_000_000
SEMA=threading.BoundedSemaphore(4); INDEX_LOCK=threading.Lock(); INDEX_ERROR=None
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')

def year_for(file,series):
    if re.search(r'\(Year unknown\)',file,re.I):return None
    for v in (file,series):
        years=re.findall(r'\(((?:18|19|20)\d{2})(?=[)\-– ])',v)
        if years:
            y=int(years[-1])
            if 1800<=y<=time.gmtime().tm_year+1:return y
    return None


def init_series_stats(c):
    c.execute('CREATE INDEX IF NOT EXISTS comics_series_order ON comics(publisher,series,title COLLATE NOCASE,id)')
    c.execute('CREATE INDEX IF NOT EXISTS comics_series_year ON comics(publisher,series,year)')
    c.execute('CREATE TABLE IF NOT EXISTS series_stats(publisher TEXT NOT NULL,series TEXT NOT NULL,file_count INTEGER NOT NULL,year INTEGER,cover_id TEXT NOT NULL,signature TEXT NOT NULL,PRIMARY KEY(publisher,series))')
    c.execute('CREATE INDEX IF NOT EXISTS series_title ON series_stats(series COLLATE NOCASE,publisher)')
    if 'start_year' not in {x[1] for x in c.execute('PRAGMA table_info(series_stats)')}:
        c.execute('ALTER TABLE series_stats ADD COLUMN start_year INTEGER')
        c.executemany('UPDATE series_stats SET start_year=? WHERE publisher=? AND series=?',[(comicvine.clean_series(s)[1] or y,p,s) for p,s,y in c.execute('SELECT publisher,series,year FROM series_stats')])
    c.execute('CREATE INDEX IF NOT EXISTS series_newest ON series_stats(start_year DESC,series COLLATE NOCASE,publisher)')
def stats_row(rows):
    rows=list(rows)
    if not rows:return None
    h=hashlib.sha256()
    for r in sorted(rows,key=lambda r:r[2]):h.update(r[2].encode())
    years=[r[3] for r in rows if r[3] is not None]
    return (rows[0][0],rows[0][1],len(rows),max(years) if years else None,rows[0][2],h.hexdigest(),comicvine.clean_series(rows[0][1])[1] or (min(years) if years else None))
def rebuild_series_stats(c):
    init_series_stats(c);c.execute('DELETE FROM series_stats')
    rows=c.execute('SELECT publisher,series,id,year FROM comics ORDER BY publisher,series,title COLLATE NOCASE,id')
    values=[stats_row(group) for _,group in itertools.groupby(rows,key=lambda r:(r[0],r[1]))]
    c.executemany('INSERT INTO series_stats VALUES (?,?,?,?,?,?,?)',values);add_tracked_placeholders(c)
def refresh_series_stats(c,pub,series):
    r=stats_row(c.execute('SELECT publisher,series,id,year FROM comics WHERE publisher=? AND series=? ORDER BY title COLLATE NOCASE,id',(pub,series)))
    if r:c.execute('INSERT OR REPLACE INTO series_stats VALUES (?,?,?,?,?,?,?)',r)
def add_source_placeholder(c,pub,series,page):
    folder=ROOT/pub/series
    if not folder.is_dir() or folder.resolve()!=folder or ROOT not in folder.parents:return False
    cur=c.execute('INSERT OR IGNORE INTO series_stats VALUES (?,?,?,?,?,?,?)',(pub,series,0,None,'','source:'+hashlib.sha256(page.encode()).hexdigest()[:20],None))
    return bool(cur.rowcount)
def source_series_covers():
    try:manifest=json.loads((DATA/'discover-covers.json').read_text())
    except (OSError,ValueError):manifest={}
    manifest={**discover_cv_covers.cached(),**manifest}
    raw={i['page']:i for i in source_releases.read()['items']}
    search={page:x.get('item',{}) for page,x in source_releases.read_search().items()}
    result={}
    for page,folder in source_releases.registrations().items():
        item=raw.get(page) or search.get(page) or {}
        cover=(manifest.get(page) or {}).get('cover')
        if not (isinstance(cover,str) and cover.startswith(('/assets/discover/','/api/source-releases/cover/'))):cover=source_releases.safe_thumb(item.get('search_cover'))
        if not cover:continue
        key=tuple(folder);when=int(item.get('listed') or 0)
        if key not in result or when>result[key][0]:result[key]=(when,cover)
    return {k:v[1] for k,v in result.items()}

def source_series_cover(pub,series):return source_series_covers().get((pub,series))
def add_tracked_placeholders(c):
    for item in new_series.tracked():
        v=item['value'];pub=item['publisher'];series=item['series']
        c.execute('INSERT OR IGNORE INTO series_stats VALUES (?,?,?,?,?,?,?)',(pub,series,0,v['start_year'],'','tracked:'+str(item['id']),v['start_year']))
    if os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1':
        for page,(pub,series) in source_releases.registrations().items():add_source_placeholder(c,pub,series,page)
def discovery_list():
    tracked={x['id']:x for x in new_series.tracked()}
    with db() as c:
        own=[(r['publisher'],r['series'],r['start_year']) for r in c.execute('SELECT publisher,series,start_year FROM series_stats')]
    local={}
    for p,s,y in own:
        name,sy=comicvine.clean_series(s)
        local.setdefault((comicvine.publisher(p),comicvine.norm(name),sy or y),[]).append((p,s))
    result=[]
    for v in new_series.feed():
        key=(comicvine.publisher(v['publisher']),comicvine.norm(v['title']),v['start_year'])
        match=local.get(key,[])
        if len(match)==1:
            p,s=match[0]
            if v['id'] not in tracked:continue
        else:
            if match:continue
            item=tracked.get(v['id']);p=item['publisher'] if item else None;s=item['series'] if item else None
        result.append({k:x for k,x in v.items() if k!='volume'}|dict(added=v['id'] in tracked,local_publisher=p,local_series=s))
    return {'items':sorted(result,key=lambda x:(x['release'],x['title']),reverse=True),'updated':new_series.last_updated(),'refreshing':DISCOVERY_STATE['refreshing'],'error':DISCOVERY_STATE.get('error')}
SOURCE_FEED_STATE={'error':None}
DISCOVERY_SOURCE_WINDOW=threading.Event()

def source_user_work_pending():
    # A manually requested download, automated followed-series download or
    # explicit bulk link check does not wait for the next discovery update.
    return bool(downloads.queue_usage()['used'] or new_series.bulk_pending(limit=1))

def discovery_refresh_cycle():
    # Only this scheduled cycle does background GetComics requests. Stop
    # background work when user transfers/checks arrive; no extra retries.
    if source_user_work_pending() or getcomics.pause_until()>time.time():return False
    DISCOVERY_SOURCE_WINDOW.set()
    try:
        source_releases.refresh()
        SOURCE_FEED_STATE['error']=None
        # Snapshot pending checks so a temporary failure doesn't loop on the
        # same listing. All network starts also pass the shared request gate.
        issues=list(source_releases.pending());bundles=list(source_releases.pending_bundles())
        if not BUNDLE_BACKGROUND_CV:
            consumed=set(downloads.processed_bundle_pages())|set(downloads.blocked_bundle_pages())
            bundles=[i for i in bundles if downloads.bundle_key(i['page']) not in consumed]
        for i,b in itertools.zip_longest(issues,bundles):
            for item,verify in ((i,lambda x:source_releases.verify(x['page'])),(b,source_releases.check_bundle)):
                if not item:continue
                if source_user_work_pending() or getcomics.pause_until()>time.time():return True
                try:verify(item)
                except (getcomics.SourceError,OSError,ValueError,sqlite3.Error):pass
        if not source_user_work_pending() and getcomics.pause_until()<=time.time():
            supply=sum(1 for i in source_feed()['extras'] if not i.get('local')) if not BUNDLE_BACKGROUND_CV else None
            source_releases.recent_bundle_step(available=supply)
        return True
    finally:DISCOVERY_SOURCE_WINDOW.clear()

def source_feed_loop():
    while True:
        try:
            if source_releases.read()['updated']<time.time()-7200:
                discovery_refresh_cycle()
        except Exception:SOURCE_FEED_STATE['error']='Source feed temporarily unavailable; saved releases retained.'
        time.sleep(7200)

def test_source_feed_loop():
    # Twice daily at 11:00/23:00 UTC (6am/6pm Eastern in winter).
    # A genuinely fresh installation gets one initial feed check, then the
    # two regular slots. Do not refresh a populated cache on every restart.
    if (source_releases.read().get('channels')!=list(source_releases.FEEDS) or not source_releases.read()['updated'] or (len(source_releases.read()['items'])<100 and source_releases.read()['updated']<time.time()-7200)) and getcomics.pause_until()<=time.time():
        try:
            discovery_refresh_cycle()
        except Exception:
            SOURCE_FEED_STATE['error']='Initial release feed not available yet; next scheduled check will retry.'
    while True:
        now=time.time()
        slot=next(t for t in (int(now//86400)*86400+39600,int(now//86400)*86400+82800,int(now//86400+1)*86400+39600) if t>now)
        time.sleep(max(1,slot-now))
        if getcomics.pause_until()>time.time():
            continue
        try:
            discovery_refresh_cycle()
        except Exception:
            SOURCE_FEED_STATE['error']='Source feed temporarily unavailable; saved releases retained.'
            logging.warning('Scheduled test release feed check deferred')

def source_link_loop():
    while True:
        try:
            if getcomics.pause_until()<=time.time() and not new_series.bulk_pending(limit=1):
                pending=source_releases.pending()
                if pending:
                    source_releases.verify(pending[0]['page'])
                    continue
        except Exception:logging.exception('Source listing check deferred')
        time.sleep(5)

def bundle_link_loop():
    supply=None;next_supply=0
    while True:
        try:
            if getcomics.pause_until()<=time.time() and not new_series.bulk_pending(limit=1):
                pending=source_releases.pending_bundles()
                if not BUNDLE_BACKGROUND_CV:
                    consumed=set(downloads.processed_bundle_pages())|set(downloads.blocked_bundle_pages())
                    pending=[i for i in pending if downloads.bundle_key(i['page']) not in consumed]
                if pending:source_releases.check_bundle(pending[0])
                else:
                    if not BUNDLE_BACKGROUND_CV and time.monotonic()>=next_supply:
                        supply=sum(1 for i in source_feed()['extras'] if not i.get('local'))
                        next_supply=time.monotonic()+60
                    source_releases.recent_bundle_step(available=supply if not BUNDLE_BACKGROUND_CV else None)
        except Exception:logging.exception('Bundle source availability deferred')
        time.sleep(5)

def bundle_title_variants(title):
    # A leading article or the article at the start of a subtitle can differ
    # between listing and authoritative catalog. All remaining words must
    # match exactly; no arbitrary substring or fuzzy title matching.
    out=set(comicvine.series_aliases(title))
    for t in list(out):
        if re.match(r'(?i)^the\s+',t):out.add(re.sub(r'(?i)^the\s+','',t))
        else:out.add('The '+t)
        parts=re.split(r'\s*[:–—]\s*|\s+-\s+',t,maxsplit=1)
        if len(parts)==2:
            sub=parts[1]
            changed=re.sub(r'(?i)^the\s+','',sub) if re.match(r'(?i)^the\s+',sub) else 'The '+sub
            out.add(parts[0]+': '+changed)
    return sorted(out)

def cached_bundle_cv_volumes(title,pub,year,allow_earlier=False):
    # Use only cached metadata on list requests; global provider pacing is
    # handled by the background refresh worker. Match exact title variants.
    candidates={}
    for name in bundle_title_variants(title):
        for v in comicvine.volume_search(name,pub,cached_only=True) or []:
            sy=str(v.get('start_year') or '')
            if not sy.isdigit() or (int(sy)>int(year) if allow_earlier else int(sy)!=int(year)) or not v.get('publisher') or pub and gcd_local.publisher(v['publisher']['name'])!=gcd_local.publisher(pub):continue
            if comicvine.title_key(v.get('name'))!=comicvine.title_key(name):continue
            candidates[v['id']]=v
    return list(candidates.values())

def cached_bundle_cv_dates(title,pub,year):
    vs=cached_bundle_cv_volumes(title,pub,year)
    if len(vs)!=1:return {}
    v=vs[0];items=comicvine.cache_get('series-issues',str(v['id'])) or []
    out={}
    for i in items:
        n=comicvine.number(i.get('issue_number'))
        if not n or i.get('volume',{}).get('id')!=v['id']:continue
        dates=[gcd_local.valid_date(i.get(k)) for k in ('store_date','cover_date')]
        values={x[:4] for x in dates if x}
        if values:out.setdefault(n,{'options':set(),'actual':None})['options'].update(values)
        if dates[0] or dates[1]:out[n]['actual']=(dates[0] or dates[1])[:4]
    return out

def cached_cv_bundle_catalog(spec,pub):
    # If the local snapshot lacks a series, use a complete, exact Comic Vine
    # volume whose verified issues cover the listing. No network on UI reads.
    title,_=comicvine.clean_series(spec['title']);year=spec['year'];wanted=set(spec['numbers'])
    matches=[]
    partial=min(int(n) for n in wanted)>1
    for v in cached_bundle_cv_volumes(title,pub,year,allow_earlier=partial):
        catalog=comicvine.cache_get('series-issues',str(v['id'])) or []
        dates={};actual={}
        for i in catalog:
            n=comicvine.number(i.get('issue_number'))
            if not n or i.get('volume',{}).get('id')!=v['id']:continue
            valid=[gcd_local.valid_date(i.get(k)) for k in ('store_date','cover_date')]
            dates.setdefault(n,set()).update(x[:4] for x in valid if x)
            if valid[0] or valid[1]:actual[n]=(valid[0] or valid[1])[:4]
        if not wanted<=set(dates):continue
        end=spec['end_year']
        if spec['year']==end and wanted==set(dates):
            end=max([end]+[int(y) for n in wanted for y in dates[n]])
        issues={n:{y for y in dates[n] if year<=int(y)<=end} for n in wanted}
        # Missing dates are not missing issue identities: require at least
        # one independently dated member and reject any conflicting known date.
        # A verified listing plus exact unique volume and all issue numbers can
        # proceed; the importer still verifies each archive member.
        if not any(issues.values()) or any(dates[n] and not ys for n,ys in issues.items()):continue
        actual={n:(actual[n] if actual.get(n) in ys else sorted(ys)[0]) for n,ys in issues.items() if ys}
        value={'id':v['id'],'title':v['name'],'publisher':v['publisher']['name'],'start_year':int(v['start_year']),'release':'','cover':'','count':int(v.get('count_of_issues') or len(catalog)),'volume':v}
        seg={'value':value,'numbers':sorted(wanted,key=int)}
        enriched={**spec,'end_year':end,'canonical_title':v['name'],'issue_year_options':{n:sorted(ys) for n,ys in issues.items()},'issue_years':actual,'issue_label_years':{},'issue_segments':{n:v['id'] for n in wanted},'issue_totals':{n:value['count'] for n in wanted},'catalog_number_verified':True}
        matches.append((enriched,[seg],issues))
    return matches[0] if len(matches)==1 else None

def exact_multi_title_plan(spec,pub):
    # Explicit multi-title consecutive runs only. Every named closed volume
    # must be unique and contribute a disjoint, completely cataloged range.
    names=re.split(r'\s+\+\s+',spec['title'])
    if not pub or len(names)<2 or len(names)>8:return None
    wanted=set(spec['numbers']);covered=set();segments=[];issues={};actual={};labels={}
    try:
        with gcd_local.conn() as c:
            for name in names:
                vs=c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year BETWEEN ? AND ? AND year_uncertain=0 AND current=0',(comicvine.norm(name),gcd_local.publisher(pub),spec['year'],spec['end_year'])).fetchall()
                if len(vs)!=1:return None
                v=vs[0];dates={};years={}
                for r,n,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()):
                    if not n or n in dates:return None
                    options={str(r[k] or '')[:4] for k in ('key_date','on_sale_date') if re.match(r'^(?:18|19|20)\d{2}',str(r[k] or ''))}
                    options={y for y in options if spec['year']<=int(y)<=spec['end_year']}
                    cover=str(r['key_date'] or '')[:4]
                    if not options or cover not in options:return None
                    dates[n]=options;years[n]=cover
                nums=set(dates)
                if not nums or len(nums)!=v['issue_count'] or nums!=set(spec['numbers'][len(covered):len(covered)+len(nums)]) or nums&covered:return None
                covered|=nums;issues.update(dates);actual.update(years);labels.update({n:v['name'] for n in nums})
                value={'id':'gcd:'+str(v['id']),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'release':'','cover':'','count':int(v['issue_count']),'volume':None}
                segments.append({'value':value,'numbers':sorted(nums,key=int)})
    except (sqlite3.Error,OSError,ValueError,TypeError):return None
    if covered!=wanted:return None
    enriched={**spec,'multi_title':True,'canonical_title':spec['title'],'issue_series_titles':labels,'issue_year_options':{n:sorted(ys) for n,ys in issues.items()},'issue_years':actual,'issue_segments':{n:seg['value']['id'] for seg in segments for n in seg['numbers']},'issue_totals':{n:seg['value']['count'] for seg in segments for n in seg['numbers']}}
    return bundle_owned_plan(enriched,segments,issues)

def bundle_plan(item):
    spec=source_releases.bundle_range(item)
    if not spec:return None
    pub=item.get('publisher') or ''
    if ' + ' in spec['title']:return exact_multi_title_plan(spec,pub)
    title,_=comicvine.clean_series(spec['title']);year=spec['year']
    # GCD 85470 documents Papercutz as this NBM series' imprint; only
    # normalize this exact historical title, never all Papercutz releases.
    if year==2013 and comicvine.title_key(title)=='bennybreakiron' and gcd_local.publisher(pub)=='papercutz':
        pub='NBM'
        fallback=cached_cv_bundle_catalog(spec,pub)
        if fallback:
            enriched,segments,issues=fallback
            # CV lists volume four in 2014; GCD records the same numbered
            # Papercutz/NBM book in 2015. Preserve the CV canonical date
            # and accept the independent GCD year as an alternate label.
            if spec['end_year']==2014 and set(spec['numbers'])=={'1','2','3','4'}:
                try:
                    with gcd_local.conn() as c:
                        row=c.execute("SELECT i.key_date,i.on_sale_date FROM issue i JOIN series s ON s.id=i.series_id WHERE s.id=85470 AND s.normalized='bennybreakiron' AND s.publisher_key='nbm' AND s.year=2013 AND i.number='4'").fetchone()
                    if row and any(str(x or '')[:4]=='2015' for x in row) and enriched['issue_years'].get('4')=='2014':
                        enriched={**enriched,'end_year':2015,'issue_year_options':{**enriched['issue_year_options'],'4':['2014','2015']}}
                        issues={**issues,'4':{'2014','2015'}}
                except (sqlite3.Error,OSError):pass
            return bundle_owned_plan(enriched,segments,issues)
    wanted=set(spec['numbers']);whole=wanted=={str(n) for n in range(1,len(wanted)+1)}
    # A missing publisher is normal for independent releases. Infer it only
    # from a unique title, start year, numeric issue catalog and date match.
    try:
        with gcd_local.conn() as c:
            verified_aliases={
                ('marvel',2011,'ultimatefalloutspidermannomore'):'Ultimate Fallout',
                ('dccomics',2006,'batmanandthemadmonk'):'Batman: The Mad Monk',
            }
            alias=verified_aliases.get((gcd_local.publisher(pub),year,comicvine.norm(title)))
            names=sorted(set(comicvine.norm(t) for t in bundle_title_variants(title)+([alias] if alias else [])))
            label_years_by_volume={}
            def candidates(keys,closed=False):
                partial=bool(pub and wanted and min(int(n) for n in wanted)>1 and not closed)
                q='SELECT * FROM series WHERE normalized IN ('+','.join('?' for _ in keys)+') AND year'+('<=?' if partial else '=?')+' AND year_uncertain=0'
                args=[*keys,year]
                if pub:q+=' AND publisher_key=?';args.append(gcd_local.publisher(pub))
                if closed:q+=' AND current=0'
                return c.execute(q,args).fetchall()
            def catalog(v):
                dates={};actuals={};label_years={}
                entries=gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall())
                entries=list(entries)
                date_end=spec['end_year']
                if whole and spec['year']==spec['end_year'] and {n for _,n,_ in entries}==wanted:
                    date_end=max([date_end]+[int(str(r[k])[:4]) for r,_,_ in entries for k in ('key_date','on_sale_date') if re.match(r'^(?:18|19|20)\d{2}',str(r[k] or ''))])
                for r,n,_ in entries:
                    if not n:continue
                    if n in dates:return None
                    options={str(r[k] or '')[:4] for k in ('key_date','on_sale_date')}
                    options={d for d in options if re.fullmatch(r'(?:18|19|20)\d{2}',d)}
                    cover=str(r['key_date'] or '')
                    if not gcd_local.valid_date(r['on_sale_date']) and re.fullmatch(r'(?:18|19|20)\d{2}-(?:01|02)-\d{2}',cover):
                        prior=int(cover[:4])-1
                        if prior>=v['year']:options.add(str(prior))
                    actual=gcd_local.valid_date(r['on_sale_date']) or gcd_local.valid_date(r['key_date'])
                    dates[n]=options
                    if actual:actuals[n]=actual[:4]
                    elif re.fullmatch(r'(?:18|19|20)\d{2}',cover[:4]):actuals[n]=cover[:4]
                    elif len(options)==1:actuals[n]=next(iter(options))
                    # Late-year covers sometimes get the following year's
                    # scanner label. Accept only inside the advertised span,
                    # keep the verified actual issue year for the destination.
                    # An issue with a verified street date in the first
                    # week of January can have a preceding-year scan label.
                    # Keep canonical release year; allow only this narrow
                    # date boundary and an exact numbered catalog match.
                    street=gcd_local.valid_date(r['on_sale_date'])
                    if street and re.fullmatch(r'(?:18|19|20)\d{2}-01-0[1-7]',street):
                        prior=str(int(street[:4])-1)
                        if spec['year']<=int(prior)<=date_end and prior not in options:
                            options.add(prior);label_years[n]=[prior]
                    if re.fullmatch(r'(?:18|19|20)\d{2}-(?:11|12)-\d{2}',cover):
                        following=str(int(cover[:4])+1)
                        if spec['year']<=int(following)<=date_end and following not in options:
                            options.add(following);label_years[n]=[following]
                if any(not dates[n] or n not in actuals for n in dates):
                    cvdates=cached_bundle_cv_dates(v['name'],v['publisher'],v['year'])
                    for n in dates:
                        if n in cvdates and (not dates[n] or n not in actuals):
                            dates[n].update(cvdates[n]['options'])
                            if cvdates[n]['actual']:actuals[n]=cvdates[n]['actual']
                label_years_by_volume[v['id']]=label_years
                return dates,actuals
            # A same-title unnumbered collected edition is not a candidate
            # for a numbered pack and must not suppress the full catalog run.
            initial=[v for v in candidates(names) if (data:=catalog(v)) and set(data[0]) & wanted]
            # Explicit numbered volumes can have a listing that starts before
            # the actual publication year. Require the complete numbered run,
            # exact base title, matching volume printed in every GCD issue,
            # compatible publisher, and a unique start year within its span.
            # Do not broaden ordinary, partial or ambiguous bundle matches.
            volume=re.search(r'(?i)\s+v(?:ol(?:ume)?\.?)?\s*0*(\d+)\s*$',spec['title'])
            if volume and whole and spec['end_year']>year:
                q='SELECT * FROM series WHERE normalized=? AND year BETWEEN ? AND ? AND year_uncertain=0 AND current=0 AND issue_count=?'
                args=[comicvine.norm(title),year,spec['end_year'],len(wanted)]
                if pub:q+=' AND publisher_key=?';args.append(gcd_local.publisher(pub))
                confirmed=[]
                for v in c.execute(q,args).fetchall():
                    members=c.execute('SELECT number,volume FROM issue WHERE series_id=?',(v['id'],)).fetchall()
                    nums={gcd_local.issue_numbers(r['number'])[0] for r in members}
                    if len(members)!=len(wanted) or nums!=wanted:continue
                    if not all(re.fullmatch(r'0*'+re.escape(str(int(volume[1]))),str(r['volume'] or '').strip()) for r in members):continue
                    verified=catalog(v)
                    if not verified or not all(verified[1].get(n) and year<=int(verified[1][n])<=spec['end_year'] for n in wanted):continue
                    confirmed.append(v)
                if len(confirmed)==1:
                    initial=confirmed
                    spec={**spec,'verified_printed_volume':str(int(volume[1]))}
                elif len(confirmed)>1:return None
            strict=bool(initial)
            if not initial and whole:
                parts=re.split(r'\s*[:–—]\s*|\s+-\s+',title,maxsplit=1)
                shortened=parts[0].strip()
                alt=set()
                if shortened!=title:alt.add(comicvine.norm(shortened))
                if re.search(r'\band the\b',title,re.I):alt.add(comicvine.norm(re.sub(r'\band the\b','the',title,flags=re.I)))
                if alt:initial=[v for v in candidates(sorted(alt),True) if int(v['issue_count'])==len(wanted)]
                if len(parts)==2:
                    # A shortened main title with exactly the same subtitle
                    # can match an expanded canonical main title; the entire
                    # closed numbered run still has to match uniquely.
                    q='SELECT * FROM series WHERE year=? AND year_uncertain=0 AND current=0 AND issue_count=? AND normalized LIKE ?'
                    args=[year,len(wanted),comicvine.norm(shortened)+'%'+comicvine.norm(parts[1])]
                    if pub:q+=' AND publisher_key=?';args.append(gcd_local.publisher(pub))
                    basewords=re.findall(r'\w+',shortened.casefold())
                    for v in c.execute(q,args):
                        cp=re.split(r'\s*[:–—]\s*|\s+-\s+',v['name'],maxsplit=1)
                        if len(cp)!=2 or comicvine.norm(cp[1])!=comicvine.norm(parts[1]):continue
                        words=re.findall(r'\w+',cp[0].casefold())
                        if words[:len(basewords)]==basewords and len(basewords)<len(words)<=len(basewords)+4 and all(x['id']!=v['id'] for x in initial):initial.append(v)
            possible=[]
            for v in initial:
                data=catalog(v)
                if not data:continue
                dates,actuals=data
                if wanted<=set(dates):
                    complete=whole and (wanted==set(dates) or (wanted<set(dates) and not v['current'] and all(re.fullmatch(r'\d+\.5',n) for n in set(dates)-wanted) and len(dates)==v['issue_count']))
                    # A single year on a whole-run pack denotes the start
                    # year; actual catalog years can span the verified run.
                    end=max([spec['end_year']]+[int(y) for n in wanted for y in dates[n]]) if complete and spec['year']==spec['end_year'] else spec['end_year']
                    exact_partial=bool(pub and strict and len(initial)==1 and comicvine.norm(v['name'])==comicvine.norm(title) and gcd_local.publisher(v['publisher'])==gcd_local.publisher(pub) and int(v['year'])==year)
                    if not any(dates[n] for n in wanted) and not exact_partial:continue
                    if any(dates[n] and not any(year<=int(y)<=end for y in dates[n]) for n in wanted):continue
                    if not strict and not complete:continue
                    # Exact publisher/title/year/number permits source-backed missing dates,
                    # but never invents them; the verified source fallback still gates filing.
                    if any(not dates[n] for n in wanted) and not complete and not exact_partial:continue
                    possible.append(([(v,dates,actuals,wanted)],end))
                    continue
                # Exact title, complete numbered closed volumes, consecutive
                # nonoverlapping issues across publishers. Never guess a
                # continuation from a partial title or conflicting volume.
                if not strict or not whole or v['current'] or not dates or not set(dates)<wanted:continue
                first=set(dates)
                if first!={str(n) for n in range(1,len(first)+1)} or len(first)!=int(v['issue_count']):continue
                if any(not dates[n] for n in first):continue
                chain=[(v,dates,actuals,first)];covered=set(first);lastyear=int(v['year'])
                while covered!=wanted:
                    options=[]
                    for nxt in c.execute('SELECT * FROM series WHERE normalized=? AND year>? AND year<=? AND year_uncertain=0 AND current=0 ORDER BY year',(v['normalized'],lastyear,year+15)).fetchall():
                        nd=catalog(nxt)
                        if not nd:continue
                        ndates,nactual=nd;nums=set(ndates)
                        if not nums or len(nums)!=int(nxt['issue_count']) or not nums<=wanted-covered:continue
                        if nums!={str(n) for n in range(len(covered)+1,len(covered)+len(nums)+1)}:continue
                        if any(not ndates[n] for n in nums):continue
                        options.append((nxt,ndates,nactual,nums))
                    if len(options)!=1:break
                    nxt,ndates,nactual,nums=options[0];chain.append(options[0]);covered|=nums;lastyear=int(nxt['year'])
                if covered==wanted:
                    end=max([spec['end_year']]+[int(y) for _,ds,_,ns in chain for n in ns for y in ds[n]]) if spec['year']==spec['end_year'] else spec['end_year']
                    if all(any(year<=int(y)<=end for y in ds[n]) for _,ds,_,ns in chain for n in ns):possible.append((chain,end))
            if len(possible)!=1:
                fallback=cached_cv_bundle_catalog(spec,pub) if not possible else None
                return bundle_owned_plan(*fallback) if fallback else None
            chain,end=possible[0]
            issues={};actuals={};segments=[];label_years={};issue_titles={}
            for v,dates,rel,nums in chain:
                title_rows=gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date,title FROM issue WHERE series_id=?',(v['id'],)).fetchall())
                for r,n,_ in title_rows:
                    if n in nums and isinstance(r['title'],str) and r['title'].strip():issue_titles[n]=r['title'].strip()
                for n in nums:
                    issues[n]={d for d in dates[n] if year<=int(d)<=end}
                    if rel.get(n) in issues[n]:actuals[n]=rel[n]
                    if n in label_years_by_volume.get(v['id'],{}):label_years[n]=label_years_by_volume[v['id']][n]
                value={'id':'gcd:'+str(v['id']),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'release':'','cover':'','count':int(v['issue_count']),'volume':None}
                segments.append({'value':value,'numbers':sorted(nums,key=int)})
            spec={**spec,'end_year':end,'canonical_title':segments[0]['value']['title'],'issue_year_options':{n:sorted(ys) for n,ys in issues.items()},'issue_years':actuals,'issue_titles':issue_titles,'issue_label_years':label_years,'issue_segments':{n:seg['value']['id'] for seg in segments for n in seg['numbers']},'issue_totals':{n:seg['value']['count'] for seg in segments for n in seg['numbers']}}
    except (sqlite3.Error,OSError,ValueError,TypeError):
        fallback=cached_cv_bundle_catalog(spec,pub)
        return bundle_owned_plan(*fallback) if fallback else None
    return bundle_owned_plan(spec,segments,issues)

# Scoped to a single feed calculation. Other requests (including filing)
# always query the current library directly, and concurrent feeds cannot
# share or leak one another's ownership snapshot.
DISCOVER_FOLDER_INDEX=contextvars.ContextVar('discover_folder_index',default=None)
@functools.lru_cache(maxsize=65536)
def discover_folder_title(series):return comicvine.title_key(comicvine.clean_series(series)[0])
@functools.lru_cache(maxsize=1024)
def discover_publisher(pub):return gcd_local.publisher(pub)

def bundle_owned_plan(spec,segments,issues):
    wanted=set(spec['numbers']);owned=set()
    with db() as c:
        for seg in segments:
            v=seg['value']
            folder_index=DISCOVER_FOLDER_INDEX.get()
            if folder_index is not None:
                try:start_year=int(v['start_year'])
                except (TypeError,ValueError):start_year=v['start_year']
                folders=folder_index.get((start_year,discover_publisher(v['publisher']),comicvine.title_key(v['title'])),[])
            else:
                folders=[dict(r) for r in c.execute('SELECT publisher,series,start_year FROM series_stats WHERE start_year=?',(v['start_year'],)) if discover_publisher(r['publisher'])==discover_publisher(v['publisher']) and discover_folder_title(r['series'])==comicvine.title_key(v['title'])]
            seg_owned=set();folder_owned={}
            for folder in folders:
                matched=set()
                for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(folder['publisher'],folder['series'])):
                    ident=comicvine.identity(dict(r),{})
                    if ident and ident[3] in seg['numbers'] and (not issues[ident[3]] or not ident[4] or str(ident[4]) in issues[ident[3]]):matched.add(ident[3])
                seg_owned.update(matched);folder_owned[(folder['publisher'],folder['series'])]=len(matched)
            # Ambiguous equivalent folders may collectively prove ownership,
            # but must never be chosen as a filing destination for missing issues.
            if len(folders)>1 and not set(seg['numbers'])<=seg_owned:return None
            seg['folder']=sorted(folders,key=lambda r:(-folder_owned[(r['publisher'],r['series'])],r['publisher'],r['series']))[0] if folders else None
            owned.update(seg_owned)
    return {'spec':spec,'value':segments[0]['value'],'folder':segments[0]['folder'],'segments':segments,'owned':len(owned),'missing':len(wanted-owned),'total':len(wanted)}

def bundle_metadata_ready(plan):
    return bool(plan and set(plan['spec']['numbers'])<=set(plan['spec']['issue_years']))

def bundle_publisher_hint(item):
    if item.get('publisher'):return item['publisher']
    page=item.get('page','')
    return 'Marvel' if page.startswith(getcomics.ORIGIN+'/marvel/') else 'DC Comics' if page.startswith(getcomics.ORIGIN+'/dc/') else ''

def source_bundle_publisher(item):
    hint=bundle_publisher_hint(item)
    tags=[hint] if hint else item.get('tags',[])
    found={}
    try:
        with gcd_local.conn() as c:
            for tag in tags:
                key=gcd_local.publisher(tag)
                if not key or key in ('othercomics','non0day','0day','comics'):continue
                known=c.execute('SELECT publisher FROM series WHERE publisher_key=? LIMIT 1',(key,)).fetchone()
                if known or key in new_series.ENGLISH:found[key]=(known[0] if known and key in ('western','antarcticpress') else hint or tag)
    except (sqlite3.Error,OSError):return None
    return next(iter(found.values())) if len(found)==1 else None

def enrich_copublished_run(run):
    """Verify an existing source-only complete pack against a unique joint-publisher catalog.
    Keep the registered folder/route; never move already-filed issues."""
    if not run.get('source_only') or not run.get('source_verified'):return run
    wanted=set(run['numbers']);keys=bundle_import.bundle_keys(run)
    if not wanted or wanted!={str(n) for n in range(1,len(wanted)+1)}:return run
    matches=[]
    try:
        with gcd_local.conn() as c:
            for v in c.execute('SELECT * FROM series WHERE normalized IN ('+','.join('?' for _ in keys)+') AND year=? AND year_uncertain=0 AND current=0 AND issue_count=?',(*sorted(keys),run['year'],len(wanted))):
                pubs={gcd_local.publisher(x.strip()) for x in v['publisher'].split(';')}
                if len(pubs)<2 or gcd_local.publisher(run['publisher']) not in pubs:continue
                dates={};actual={}
                for i,n,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()):
                    options={str(i[k] or '')[:4] for k in ('key_date','on_sale_date') if re.match(r'^(?:18|19|20)\d{2}',str(i[k] or ''))}
                    date=gcd_local.valid_date(i['on_sale_date']) or gcd_local.valid_date(i['key_date'])
                    if not n or n in dates or not date or not options:break
                    dates[n]=sorted(y for y in options if run['year']<=int(y)<=run['end_year']+1);actual[n]=date[:4]
                    if not dates[n]:break
                if set(dates)!=wanted or any(not run['year']<=int(y)<=run['end_year']+1 for y in actual.values()):continue
                matches.append((v,dates,actual))
    except (sqlite3.Error,OSError,ValueError,TypeError):return run
    if len(matches)!=1:return run
    v,dates,actual=matches[0]
    return {**run,'source_only':False,'catalog_copublished':True,'canonical_title':v['name'],'end_year':max([run['end_year']]+[int(y) for ys in dates.values() for y in ys]),'issue_years':actual,'issue_year_options':dates,'issue_segments':{n:'gcd:'+str(v['id']) for n in wanted},'issue_totals':{n:len(wanted) for n in wanted}}

def exact_bundle_catalog_without_hint(item,spec):
    # Source category is not publisher evidence. If the hinted publisher
    # has no match, an independently unique, full numbered GCD volume with
    # exact title/date can override the category without guessing.
    if not spec or set(spec['numbers'])!={str(i) for i in range(1,len(spec['numbers'])+1)}:return None
    plan=bundle_plan({**item,'publisher':''})
    if not plan or not bundle_metadata_ready(plan) or len(plan.get('segments',[]))!=1:return None
    value=plan['value']
    keys={comicvine.title_key(t) for t in bundle_title_variants(comicvine.clean_series(spec['title'])[0])}
    if not value.get('gcd_id') or comicvine.title_key(value['title']) not in keys or value['start_year']!=spec['year'] or value['count']!=len(spec['numbers']):return None
    return plan

def source_bundle_fallback(item,catalog=None,states=None,records=None):
    page=item.get('page','')
    if not page or not getcomics.safe_page(page):return None
    states=source_releases.bundle_catalog_states() if states is None else states
    records=source_releases.source_bundle_records() if records is None else records
    record=records.get(page)
    if record:
        run=enrich_copublished_run(record['run']);nums=set(run['numbers'])
        if run.get('source_only') and catalog and catalog['spec'].get('multi_title') and set(catalog['spec']['numbers'])==nums and catalog['spec']['title']==run['title']:
            with db() as c:
                occupied=c.execute('SELECT 1 FROM comics WHERE publisher=? AND series=? LIMIT 1',(record['publisher'],record['series'])).fetchone()
            if not occupied:return {**catalog,'spec':{**catalog['spec'],'source_verified':True,'source_page':page,'source_only':False},'corrected_source_record':run}

        if run.get('source_only') and catalog and bundle_metadata_ready(catalog) and len(catalog.get('segments',[]))==1:
            v=catalog['value'];spec=catalog['spec']
            if (v.get('gcd_id') and comicvine.title_key(v['title']) in bundle_import.bundle_keys(run)
                and gcd_local.publisher(v['publisher'])==gcd_local.publisher(run['publisher'])
                and v['start_year']==run['year'] and set(spec['numbers'])==nums and all(spec['issue_year_options'].get(n) for n in nums)):
                run={**run,**{k:spec[k] for k in ('end_year','canonical_title','issue_year_options','issue_years','issue_segments','issue_totals','issue_titles','issue_label_years') if k in spec},'source_only':False,'catalog_enriched':True}

        if run.get('source_only'):
            exact=exact_bundle_catalog_without_hint(item,run)
            if exact and gcd_local.publisher(exact['value']['publisher'])!=gcd_local.publisher(run['publisher']):
                return {**exact,'spec':{**exact['spec'],'source_verified':True,'source_page':page,'source_only':False},'corrected_source_record':run}

        value={'id':'source:'+page,'title':run['canonical_title'],'publisher':run['publisher'],'start_year':run['year'],'count':len(nums),'source_only':bool(run.get('source_only'))}
        folder={'publisher':record['publisher'],'series':record['series'],'start_year':run['year']}
        owned=set()
        with db() as c:
            for n in nums:
                r=(run.get('issue_targets') or {}).get(n) or folder
                for row in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(r['publisher'],r['series'])):
                    ident=comicvine.identity(dict(row),{})
                    if ident and ident[3]==n:owned.add(n);break
        return {'spec':run,'value':value,'folder':folder,'segments':[],'source_record':True,'owned':len(owned),'missing':len(nums-owned),'total':len(nums)}
    state=states.get(page,{}).get('state')
    if source_releases.bundle_status().get(page)!='matched':return None
    # A unique existing GCD series with the exact requested numbers can use
    # source-backed dates as soon as the source is verified, without waiting for CV.
    if catalog and (catalog.get('value',{}).get('gcd_id') or catalog['spec'].get('catalog_number_verified')) and len(catalog.get('segments',[]))==1:
        return {**catalog,'spec':{**catalog['spec'],'source_verified':True,'source_page':page,'source_only':False}}
    spec=source_releases.bundle_range(item)
    if not spec:return None
    if not catalog:
        exact=exact_bundle_catalog_without_hint(item,spec)
        if exact:return {**exact,'spec':{**exact['spec'],'source_verified':True,'source_page':page,'source_only':False}}
    if state not in ('unavailable','incomplete','local_only'):return None
    # Local-only is not evidence that a remote catalog is absent. Never
    # relax an ambiguous or multi-volume partial catalog solely to save calls.
    if state=='local_only' and catalog:return None
    if catalog:return {**catalog,'spec':{**catalog['spec'],'source_verified':True,'source_page':page,'source_only':False}}
    pub=source_bundle_publisher(item);nums=set(spec['numbers'])
    if not pub or nums not in ({str(n) for n in range(1,len(nums)+1)},{str(n) for n in range(len(nums))}):return None
    title,_=comicvine.clean_series(spec['title'])
    cached=cached_bundle_cv_volumes(title,pub,spec['year'])
    if len(cached)>1 or state=='local_only' and cached:return None
    try:
        with gcd_local.conn() as c:
            keys=sorted({comicvine.norm(t) for t in bundle_title_variants(title)})
            candidates=c.execute('SELECT id FROM series WHERE publisher_key=? AND normalized IN ('+','.join('?' for _ in keys)+') AND year=? AND year_uncertain=0',(gcd_local.publisher(pub),*keys,spec['year'])).fetchall()
            if len(candidates)>1 or state=='local_only' and candidates:return None
    except (sqlite3.Error,OSError):return None
    value={'id':'source:'+page,'title':title,'publisher':pub,'start_year':spec['year'],'count':len(nums),'source_only':True}
    spec={**spec,'canonical_title':title,'issue_year_options':{n:[] for n in nums},'issue_years':{},'issue_segments':{n:value['id'] for n in nums},'issue_totals':{n:len(nums) for n in nums},'source_verified':True,'source_page':page,'source_only':True}
    return bundle_owned_plan(spec,[{'value':value,'numbers':spec['numbers']}],{n:set() for n in nums})

def corrected_original_bundle_catalog(plan):
    if not plan or len(plan.get('segments',[]))!=1:return plan
    v=plan['value'];spec=plan['spec']
    if (comicvine.publisher(v.get('publisher'))!='crossgen' or bundle_import.title_key(v.get('title'))!='theredstarswordoflies'
        or v.get('start_year')!=2006 or set(spec.get('numbers',[]))!={'1','2','3'}
        or spec.get('issue_years')!={'1':'2006','2':'2007','3':'2008'}):return plan
    try:
        with gcd_local.conn() as c:
            rows=c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year=2006 AND year_uncertain=0 AND current=0 AND issue_count=3',('theredstarswordoflies','archangelstudios')).fetchall()
            if len(rows)!=1:return plan
            r=rows[0]
            issues=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(r['id'],)).fetchall()
            if {n for _,n,_ in gcd_local.catalog_number_rows(issues)}!={'1','2','3'}:return plan
        value={'id':'gcd:'+str(r['id']),'gcd_id':r['id'],'title':r['name'],'publisher':r['publisher'],'start_year':r['year'],'release':'','cover':'','count':3,'volume':None}
        corrected={**spec,'canonical_title':r['name'],'issue_segments':{n:value['id'] for n in spec['numbers']},'corrected_original_publisher':True}
        result=bundle_owned_plan(corrected,[{'value':value,'numbers':spec['numbers']}],{n:set(spec['issue_year_options'][n]) for n in spec['numbers']})
        return result or plan
    except (sqlite3.Error,OSError,ValueError,TypeError,KeyError):return plan

def previous_year_numbered_volume(item):
    # A source may label an entire explicitly numbered first volume with
    # its final cover year. Require a unique closed, exact full GCD run
    # starting one year earlier, with first and last cover dates proving
    # the interval. Never widen ordinary partial or unnumbered releases.
    spec=source_releases.bundle_range(item)
    if not spec or spec['year']!=spec['end_year'] or not re.search(r'\bv(?:ol(?:ume)?\.?)?\s*0*1\s*$',spec['title'],re.I):return None
    nums=set(spec['numbers']);pub=bundle_publisher_hint(item) or source_bundle_publisher(item)
    if not pub or nums!={str(i) for i in range(1,len(nums)+1)}:return None
    title,_=comicvine.clean_series(spec['title']);year=spec['year']
    try:
        with gcd_local.conn() as c:
            rows=c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year_uncertain=0 AND year<=? ORDER BY year',(comicvine.norm(title),gcd_local.publisher(pub),year)).fetchall()
            if len(rows)!=1:return None
            v=rows[0]
            if v['year']!=year-1 or v['current'] or v['issue_count']!=len(nums):return None
            issues={n:r for r,n,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall())}
            if set(issues)!=nums or str(issues['1']['key_date'] or '')[:4]!=str(year-1) or str(issues[str(len(nums))]['key_date'] or '')[:4]!=str(year):return None
            if any(str(r['key_date'] or '')[:4] not in (str(year-1),str(year)) for r in issues.values()):return None
        label=re.sub(r'\('+str(year)+r'\)\s*$',f'({year-1}-{year})',item['title'])
        if label==item['title']:return None
        plan=bundle_plan({**item,'title':label,'year':year-1,'publisher':pub})
        if not bundle_metadata_ready(plan) or plan['value'].get('gcd_id')!=v['id'] or set(plan['spec']['numbers'])!=nums:return None
        return {**plan,'spec':{**plan['spec'],'title':spec['title'],'corrected_source_start_year':True,'source_verified':True,'source_page':item['page'],'source_only':False}}
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):return None

def bundle_download_plan(item,states=None,records=None):
    plan=corrected_original_bundle_catalog(bundle_plan(item))
    records=source_releases.source_bundle_records() if records is None else records
    record=records.get(item.get('page'))
    if not plan and (not record or record['run'].get('source_only')) and source_releases.bundle_status().get(item.get('page'))=='matched':
        corrected=previous_year_numbered_volume(item)
        if corrected:
            if record:return {**corrected,'corrected_source_record':record['run']}
            return corrected
    if record:return source_bundle_fallback(item,plan,states,records)
    if bundle_metadata_ready(plan):return plan
    if not BUNDLE_BACKGROUND_CV:
        # Read-only, computed at request time; no queued remote work, and
        # don't overwrite actual catalog results with a synthetic status.
        states=dict(source_releases.bundle_catalog_states() if states is None else states)
        if states.get(item.get('page'),{}).get('state') not in ('unavailable','incomplete'):
            states[item['page']]={'state':'local_only'}
    return source_bundle_fallback(item,plan,states,records) or plan

def bundle_download_ready(plan):
    return bundle_metadata_ready(plan) or bool(plan and plan['spec'].get('source_verified'))

def bundle_metadata_step(only_page=None):
    if not BUNDLE_BACKGROUND_CV and only_page is None:return False
    now=int(time.time());states=source_releases.bundle_catalog_states();registered=source_releases.registrations();records=source_releases.source_bundle_records()
    # Don't keep rewriting every pending row while the entire provider budget is full.
    if only_page is None and comicvine.KEY.is_file() and not cv_available(comicvine.BACKGROUND_LIMIT):return False
    processed=set(downloads.processed_bundle_pages())
    selected=source_releases.lookup_item(only_page) if only_page else None
    candidates=[selected] if selected and source_releases.small_bundle(selected) and source_releases.bundle_status().get(only_page)=='matched' else [] if only_page else source_releases.metadata_bundle_items()
    for item in sorted(candidates,key=lambda i:(i['page'] in registered, bool(states.get(i['page'])), states.get(i['page'],{}).get('next_at',0))):
        if downloads.bundle_is_blocked(item['page']) or downloads.bundle_key(item['page']) in processed:continue
        state=states.get(item['page'],{})
        pub=None
        if only_page is None and state.get('next_at',0)>now and state.get('state')!='ready':
            if state.get('state')!='unavailable':continue
            spec=source_releases.bundle_range(item)
            if not spec or min(int(n) for n in spec['numbers'])<=1:continue
            pub=source_bundle_publisher(item) or bundle_publisher_hint(item)
            title,_=comicvine.clean_series(spec['title'])
            candidates=cached_bundle_cv_volumes(title,pub,spec['year'],allow_earlier=True)
            if not any(int(v['start_year'])<spec['year'] for v in candidates):continue
            with source_releases.check_conn() as c:
                c.execute('CREATE TABLE IF NOT EXISTS bundle_partial_metadata_revision(page TEXT PRIMARY KEY,revision INTEGER NOT NULL)')
                if c.execute('SELECT 1 FROM bundle_partial_metadata_revision WHERE page=? AND revision>=1',(item['page'],)).fetchone():continue
                c.execute('INSERT OR REPLACE INTO bundle_partial_metadata_revision VALUES (?,1)',(item['page'],))
        pub=pub or source_bundle_publisher(item) or bundle_publisher_hint(item);plan=bundle_plan({**item,'publisher':pub})
        if bundle_metadata_ready(plan) or plan and plan['missing']==0 or bundle_download_ready(source_bundle_fallback(item,plan,states,records)):continue
        spec=source_releases.bundle_range(item)
        if not spec:continue
        if not comicvine.KEY.is_file():
            source_releases.save_bundle_catalog_state(item['page'],'incomplete' if plan else 'unavailable','Comic Vine is not configured; local catalog incomplete.',now+3600)
            return True
        if not cv_available(min(comicvine.HOUR_LIMIT,120)):
            source_releases.save_bundle_catalog_state(item['page'],'delayed','Metadata provider temporarily unavailable; automatic retry scheduled.',now+300)
            return True
        title,_=comicvine.clean_series(spec['title']);year=spec['year']
        if plan:title=plan['value']['title'];pub=plan['value']['publisher'];year=plan['value']['start_year']
        source_releases.save_bundle_catalog_state(item['page'],'checking','Checking exact catalog identity.',now+300)
        partial=min(int(n) for n in spec['numbers'])>1
        candidates=cached_bundle_cv_volumes(title,pub,year,allow_earlier=partial);temporary=False
        if not candidates:
            if not comicvine.LOCK.acquire(timeout=3):temporary=True
            else:
                try:
                    for name in [title]+[x for x in bundle_title_variants(title) if x!=title]:
                        if not cv_available(min(comicvine.HOUR_LIMIT,120)):temporary=True;break
                        comicvine.volume_search(name,pub or None)
                        candidates=cached_bundle_cv_volumes(title,pub,year,allow_earlier=partial)
                        if candidates:break
                except (comicvine.Temporary,OSError,ValueError,sqlite3.Error):temporary=True
                finally:comicvine.LOCK.release()
        if 0<len(candidates)<=3:
            for v in candidates:
                if not cv_available(min(comicvine.HOUR_LIMIT,120)):temporary=True;break
                result=comicvine.series_gaps([],volume=v)
                if result.get('state') in ('temporary','checking'):temporary=True
        result=bundle_plan({**item,'publisher':bundle_publisher_hint(item)})
        if bundle_metadata_ready(result):status,message,next_at='ready','Exact catalog metadata verified.',now+86400
        elif temporary:status,message,next_at='delayed','Metadata lookup deferred; automatic retry scheduled.',now+300
        else:status,message,next_at=('incomplete','Catalog lacks issue dates; source matching may be available.',now+12*3600) if result else ('unavailable','No unique matching catalog volume; source matching may be available.',now+12*3600)
        source_releases.save_bundle_catalog_state(item['page'],status,message,next_at)
        with source_releases.check_conn() as c:
            c.execute('CREATE TABLE IF NOT EXISTS bundle_metadata_retry(page TEXT PRIMARY KEY,next_at INTEGER NOT NULL)')
            c.execute('INSERT OR REPLACE INTO bundle_metadata_retry VALUES (?,?)',(item['page'],next_at))
        return True
    return False

def manual_bundle_metadata(page):
    item=source_releases.lookup_item(page)
    if not item or not source_releases.recent_bundle(item) or not source_releases.small_bundle(item) or source_releases.bundle_status().get(page)!='matched':
        raise ValueError('Select a verified numbered bundle from search.')
    if downloads.bundle_is_blocked(page) or downloads.bundle_is_processed(page):raise ValueError('Bundle is unavailable or already processed.')
    def visible():
        return source_feed({'updated':int(time.time()),'items':[],'extras':[item]})['extras']
    ready=visible()
    if ready:return {'item':ready[0],'message':'Bundle already matched locally.'}
    if not comicvine.KEY.is_file():return {'message':'Comic Vine is not configured.'}
    if not cv_available(min(comicvine.HOUR_LIMIT,120)):return {'message':'Comic Vine is temporarily unavailable; retry later.'}
    if not BUNDLE_METADATA_LOCK.acquire(blocking=False):return {'message':'Another bundle metadata lookup is running.'}
    try:bundle_metadata_step(only_page=page)
    finally:BUNDLE_METADATA_LOCK.release()
    ready=visible()
    if ready:return {'item':ready[0],'message':'Bundle metadata matched.'}
    state=source_releases.bundle_catalog_states().get(page,{})
    return {'message':state.get('message') or 'No unique verified catalog match.'}

def bundle_metadata_loop():
    while True:
        try:worked=bundle_metadata_step()
        except Exception:logging.exception('Bundle catalog metadata deferred');worked=False
        time.sleep(15 if worked else 45)

def materialize_bundle_plan(plan):
    # Register each exact catalog volume once; route issues by their actual
    # publisher and volume, not the publisher inferred from the first issue.
    if plan.get('source_record'):
        run=plan['spec']
        if run.get('catalog_copublished') or run.get('catalog_enriched'):source_releases.register_source_bundle(run['source_page'],run)
        return run
    routes={}
    for segment in plan['segments']:
        if segment['value'].get('source_only'):
            v=segment['value'];folder=segment['folder']
            if not folder:
                pub=safe_release_name(v['publisher']);ser=new_series.folder_name(v);path=ROOT/pub/ser
                if path.resolve()!=path or ROOT not in path.parents:raise ValueError('Unsafe source-matched destination')
                if not INDEX_LOCK.acquire(timeout=10):raise ValueError('Index is busy')
                try:
                    path.mkdir(parents=True,exist_ok=True)
                    with sqlite3.connect(DB,timeout=10) as c:added=add_source_placeholder(c,pub,ser,plan['spec']['source_page'])
                    if added:new_series.note_recent_addition(pub,ser)
                finally:INDEX_LOCK.release()
                folder={'publisher':pub,'series':ser}
        else:folder=segment['folder'] or register_new_series(segment['value']['id'],verified=segment['value'],followed=False)
        for n in segment['numbers']:routes[n]={'publisher':folder['publisher'],'series':folder['series']}
    primary=routes[plan['spec']['numbers'][0]]
    run={**plan['spec'],**primary,'issue_targets':routes}
    if run.get('source_verified'):source_releases.register_source_bundle(run['source_page'],run)
    return run

def source_downloads_enabled():
    # Explicitly selected releases work in either worker mode; seed-only previews stay locked.
    return not (DATA/'discover-seed.json').is_file() or os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1'

def release_year_title_key(title,year):
    # Only relocate a single explicit matching release-year token; never
    # remove other years or accept a different title/annual edition.
    pattern=r'(?<!\w)'+re.escape(str(year))+r'(?!\w)'
    if len(re.findall(pattern,str(title)))!=1:return None
    return comicvine.title_key(re.sub(pattern,'',str(title)))

def known_first_issue_variant(item,known):
    if comicvine.number(item.get('number'))!='1' or not item.get('publisher'):return None
    key=release_year_title_key(item['title'],item['year'])
    if not key:return None
    variants=[]
    for v in known:
        if comicvine.publisher(v.get('publisher'))!=comicvine.publisher(item['publisher']):continue
        if release_year_title_key(v.get('title',''),item['year'])!=key:continue
        if str(v.get('start_year'))!=str(item['year']):continue
        # A current confirmed first-issue date must agree with this listing's year.
        if str(v.get('release') or '')[:4]!=str(item['year']):continue
        variants.append(v)
    return variants[0] if len(variants)==1 else None

def mark_discover_issue_ownership(items,folders_by_page):
    # Only read indexed files in the matched volume(s), not the entire library.
    # The series association remains available for navigation. Exact issue
    # presence is a separate flag, used by active search and ownership badges.
    owned={}
    folders=set().union(*folders_by_page.values()) if folders_by_page else set()
    if folders:
        with db() as c:
            for pub,series in folders:
                rows=c.execute('SELECT publisher,series,title,year FROM comics WHERE publisher=? AND series=?',(pub,series))
                owned[(pub,series)]={ident[3] for row in rows if not re.search(r'(?:\bissues?\s*|#\s*)\d+(?:\.\d+)?\s*(?:[-–—,&+]|and)\s*#?\s*\d+',row['title'],re.I) and (ident:=comicvine.identity(dict(row),{}))}
    for item in items:
        number=comicvine.number(item.get('number'))
        item['issue_owned']=bool(number and any(number in owned.get(folder,()) for folder in folders_by_page.get(item['page'],())))

RANDOM_FEED_SNAPSHOT=(0,None)
def source_feed(raw=None):
    global RANDOM_FEED_SNAPSHOT
    token=DISCOVER_FOLDER_INDEX.set(None)
    try:
        result=_source_feed(raw)
        if raw is None:RANDOM_FEED_SNAPSHOT=(time.monotonic(),result)
        return result
    finally:DISCOVER_FOLDER_INDEX.reset(token)

def _source_feed(raw=None):
    if raw is None:
        raw=source_releases.read()
        # Empty query: actual verified recent small packs, not just latest news RSS.
        raw={**raw,'extras':source_releases.recent_bundle_items()}
    checks=source_releases.checks()
    preview_seed={}
    cover_manifest={}
    try:preview_seed=json.loads((DATA/'discover-seed.json').read_text()).get('public',{})
    except (OSError,ValueError):pass
    try:cover_manifest=json.loads((DATA/'discover-covers.json').read_text())
    except (OSError,ValueError):pass
    cv_covers=discover_cv_covers.cached()
    preview=(DATA/'discover-seed.json').is_file()
    with db() as c:local=[dict(r) for r in c.execute('SELECT publisher,series,start_year,file_count FROM series_stats')]
    known=new_series.feed();tracked={x['id']:x for x in new_series.tracked()}
    tracked_by_folder={(x['publisher'],x['series']):x['value'] for x in tracked.values()}
    names={comicvine.publisher(x['publisher']):x['publisher'] for x in local+known}
    standard={'ignitionpress':'Ignition Press','marvel':'Marvel','dccomics':'DC Comics','image':'Image Comics','darkhorsecomics':'Dark Horse Comics','dynamiteentertainment':'Dynamite Entertainment','boomstudios':'BOOM! Studios','idwpublishing':'IDW Publishing','archiecomics':'Archie Comics','titancomics':'Titan Comics','valiantentertainment':'Valiant Entertainment','onipress':'Oni Press','madcavestudios':'Mad Cave Studios','rebellion':'Rebellion','fantagraphics':'Fantagraphics','vaultcomics':'Vault Comics'}
    alias={'dynamite':'dynamiteentertainment','idw':'idwpublishing','madcave':'madcavestudios','archie':'archiecomics','boom':'boomstudios','fantagraphicsbooks':'fantagraphics','titan':'titancomics','ignitionpress':'ignitionpress'}
    @functools.lru_cache(maxsize=1024)
    def key_pub(x):
        k=comicvine.publisher(x)
        return alias.get(k,k)
    index={}
    for x in local:
        index.setdefault((key_pub(x['publisher']),discover_folder_title(x['series'])),[]).append(x)
    cvindex={}
    for x in known:cvindex.setdefault((key_pub(x['publisher']),comicvine.title_key(x['title'])),[]).append(x)
    registrations=source_releases.registrations();metadata=source_releases.metadata()
    local_exact={(i['publisher'],i['series']):i for i in local}
    if raw.get('extras'):
        folder_index={}
        for i in local:
            k=(i['start_year'],discover_publisher(i['publisher']),discover_folder_title(i['series']))
            folder_index.setdefault(k,[]).append({k:i[k] for k in ('publisher','series','start_year')})
        DISCOVER_FOLDER_INDEX.set(folder_index)
    items=[]
    ownership_folders={}
    for r in raw['items']:
        if r['page'].startswith(getcomics.ORIGIN+'/marvel/'):pub='marvel'
        elif r['page'].startswith(getcomics.ORIGIN+'/dc/'):pub='dccomics'
        else:
            tags={key_pub(t) for t in r['tags']} & (set(names)|set(new_series.ENGLISH)|set(standard))
            pub=next(iter(tags)) if len(tags)==1 else ''
            if len(tags)>1 and gcd_local.ready():
                try:
                    exact=gcd_local.release_match(r['title'],r['number'],r['year'],tags)
                    if exact:pub=key_pub(exact['publisher'])
                    else:
                        proven=[k for k in tags if gcd_local.release_count({**r,'publisher':k})]
                        if len(proven)==1:pub=proven[0]
                except (sqlite3.Error,OSError,ValueError,TypeError):pass
            if not tags:
                confirmed=gcd_local.verified_release_publisher(r['title'],r['year'])
                if confirmed:pub=key_pub(confirmed)
        normalized=comicvine.title_key(r['title'])
        if normalized=='isawspawnatwistedchristmastale' and r['year']==2026 and pub=='image':normalized='isawspawn'
        candidates=[i for i in index.get((pub,normalized),[]) if i['start_year'] and int(i['start_year'])<=r['year']+1] if pub else []
        if r['number']=='1':
            newest=[i for i in candidates if abs(int(i['start_year'])-r['year'])<=1]
            candidates=newest
        possible=[v for v in cvindex.get((pub,normalized),[]) if r['number']=='1' and abs(int(v['start_year'])-r['year'])<=1] if pub else []
        matched=candidates[0] if len(candidates)==1 else None
        v=possible[0] if len(possible)==1 else None
        # GCD is a local fallback; CV keeps its identity and existing folder names.
        gcd=None
        if gcd_local.ready():
            try:
                gcd=gcd_local.release_match(r['title'],r['number'],r['year'],[pub] if pub else [t for t in r['tags'] if comicvine.norm(t) not in ('0day','othercomics',normalized)])
            except (sqlite3.Error,OSError,ValueError,TypeError):
                pass
        if gcd and v and (gcd_local.publisher(v['publisher'])!=gcd_local.publisher(gcd['publisher']) or int(v['start_year'])!=gcd['start_year']):
            gcd=None
        if gcd and not matched and not v:
            exact=[i for i in index.get((key_pub(gcd['publisher']),comicvine.title_key(gcd['title'])),[]) if i['start_year']==gcd['start_year']]
            if len(exact)==1:matched=exact[0]
        if not matched and v and v['id'] in tracked:
            t=tracked[v['id']];matched={'publisher':t['publisher'],'series':t['series'],'file_count':0}
        item={**r,'publisher':names.get(pub) or (v['publisher'] if v else gcd['publisher'] if gcd else None) or standard.get(pub),'local':None,'candidate':None,'gcd_metadata':gcd,'source_check':checks.get(r['page'])}
        registered=registrations.get(r['page'])
        if registered:matched=local_exact.get(tuple(registered)) or matched
        saved=(metadata.get(r['page']) or {}).get('value')
        count=None;local_count=None
        if (not registered and (not matched or gcd or saved or v)) or gcd:
            try:local_count=gcd_local.release_count(item)
            except (sqlite3.Error,OSError,ValueError,TypeError):pass
        identity=saved or (v if r['number']=='1' else None) or gcd or local_count
        if identity and not registered:
            exact=[i for i in index.get((key_pub(identity['publisher']),comicvine.title_key(identity['title'])),[]) if i['start_year']==identity['start_year']]
            # Multiple folder variants for the same verified title/publisher/year
            # are already in the catalog. Prefer the established populated folder.
            if exact:matched=sorted(exact,key=lambda i:(-i['file_count'],i['series'].casefold()))[0]
            else:matched=None
        if pub and not gcd and (not matched or not matched.get('start_year')):
            alias_folder=single_alias_folder(item['publisher'] or pub,r['title'],r['number'],r['year'])
            if alias_folder:
                matched=local_exact.get((alias_folder['publisher'],alias_folder['series'])) or matched
        if matched:
            item['local']={'publisher':matched['publisher'],'series':matched['series'],'files':matched['file_count']}
            folders={(matched['publisher'],matched['series'])}
            # Exact same canonical title/publisher/start year may exist in legacy
            # alternate folders. Never count an issue in a different volume.
            start_year=matched.get('start_year') or comicvine.clean_series(matched['series'])[1]
            if start_year:
                folders.update((i['publisher'],i['series']) for i in index.get((key_pub(matched['publisher']),discover_folder_title(matched['series'])),[]) if i['start_year']==start_year)
            ownership_folders[item['page']]=folders
        elif v:item['candidate']={k:v[k] for k in ('id','title','publisher','start_year','cover','count')}
        if saved and int(saved.get('count') or 0)>0:count={'count':int(saved['count']),'estimated':False,'provider':'Comic Vine'}
        elif v and int(v.get('count') or 0)>0:count={'count':int(v['count']),'estimated':False,'provider':'Comic Vine'}
        elif local_count and (not matched or (key_pub(matched['publisher'])==key_pub(local_count['publisher']) and discover_folder_title(matched['series'])==comicvine.title_key(local_count['title']) and matched.get('start_year')==local_count['start_year'])):count=local_count
        if not count and matched:
            cached=tracked_by_folder.get((matched['publisher'],matched['series'])) or {}
            if int(cached.get('count') or 0)>0:count={'count':int(cached['count']),'estimated':True,'provider':'Cached series metadata'}
        public=preview_seed.get(r['page'],{})
        item['publisher']=item['publisher'] or (saved or {}).get('publisher') or public.get('publisher') or standard.get(pub)
        item['series_count']=count
        item['series_identity']={'title':identity['title'],'start_year':identity['start_year'],'publisher':identity['publisher']} if identity else None
        # Exact volume identity only. An unresolved title alone is not a
        # series identity: reboots and same-name publishers must stay separate.
        if matched:
            sy=matched.get('start_year') or comicvine.clean_series(matched['series'])[1]
            item['series_group']=['volume',key_pub(matched['publisher']),discover_folder_title(matched['series']),sy] if sy else ['folder',matched['publisher'],matched['series']]
        elif identity and identity.get('start_year'):
            item['series_group']=['volume',key_pub(identity['publisher']),comicvine.title_key(identity['title']),identity['start_year']]
        else:item['series_group']=['release',item['page']]
        item['cover']=(cover_manifest.get(r['page']) or {}).get('cover') or (cv_covers.get(r['page']) or {}).get('cover') or source_releases.safe_thumb(r.get('search_cover'))
        items.append(item)
    mark_discover_issue_ownership(items,ownership_folders)
    blocked=set(downloads.blocked_bundle_pages())|set(downloads.processed_bundle_pages())
    extras=[];bundle_status=source_releases.bundle_status() if raw.get('extras') else {};catalog_states=source_releases.bundle_catalog_states() if raw.get('extras') else {};source_records=source_releases.source_bundle_records() if raw.get('extras') else {}
    for r in raw.get('extras',[]):
        if not source_releases.recent_bundle(r) or downloads.bundle_key(r['page']) in blocked or bundle_status.get(r['page'])!='matched':continue
        tags={key_pub(t) for t in r.get('tags',[])} & (set(names)|set(new_series.ENGLISH)|set(standard))
        pub=next(iter(tags)) if len(tags)==1 else 'marvel' if r['page'].startswith(getcomics.ORIGIN+'/marvel/') else 'dccomics' if r['page'].startswith(getcomics.ORIGIN+'/dc/') else ''
        registered=registrations.get(r['page']);owned=local_exact.get(tuple(registered)) if registered else None
        if not owned and r.get('kind')=='collection' and pub:
            matches=[i for i in local if key_pub(i['publisher'])==pub and i['file_count']>0 and source_releases.normalized_extra_title(re.sub(r'\s*\[Collection\]$','',i['series']))==source_releases.normalized_extra_title(r['title']) and i.get('start_year')==r['year']]
            if len(matches)==1:owned=matches[0]
        bundle_pub=names.get(pub) or standard.get(pub)
        plan=bundle_download_plan({**r,'publisher':bundle_pub},catalog_states,source_records)
        # Discover is an actionable list. The metadata worker retains and
        # retries unseen/unmatched bundles independently; never show a dead button.
        if not bundle_download_ready(plan):continue
        if plan and not bundle_pub:bundle_pub=plan['value']['publisher']
        if plan and plan['missing']==0 and plan['folder']:owned={**plan['folder'],'file_count':plan['owned']}
        elif plan and plan['missing']>0:owned=None
        extras.append({**r,'bundle_ready':bundle_download_ready(plan),'bundle_metadata_state':('source' if plan and plan['spec'].get('source_verified') else 'ready' if bundle_metadata_ready(plan) else catalog_states.get(r['page'],{}).get('state','pending')),'bundle_metadata_message':catalog_states.get(r['page'],{}).get('message'),'bundle_coverage':{k:plan[k] for k in ('owned','missing','total')} if plan else None,'publisher':bundle_pub,'local':{'publisher':owned['publisher'],'series':owned['series'],'files':owned['file_count']} if owned and owned['file_count']>0 else None,'cover':(cover_manifest.get(r['page']) or {}).get('cover') or (cv_covers.get(r['page']) or {}).get('cover') or source_releases.safe_thumb(r.get('search_cover'))})
    return {'updated':raw['updated'],'items':items,'extras':extras,'error':SOURCE_FEED_STATE['error'],'preview':preview,'downloads_enabled':source_downloads_enabled()}
def release_alert_state(data=None):
    data=data if data is not None else release_notifications.state()
    raw=source_releases.read()
    pages=[i['page'] for i in raw.get('items',[]) if re.fullmatch(r'\d+(?:\.\d+)?',str(i.get('number','')))]
    alert_ids={x['id'] for x in data['items'] if x['kind']=='bundle'}
    relevant=[i for i in source_releases.recent_bundle_items() if hashlib.sha256(i['page'].rstrip('/').encode()).hexdigest() in alert_ids] if alert_ids else []
    if relevant:
        pages.extend(i['page'] for i in source_feed({'updated':raw.get('updated',0),'items':[],'extras':relevant})['extras'])
    manual=os.environ.get("COMICS_MANUAL_ONLY",os.environ.get("COMICS_TEST_MANUAL_ONLY"))=="1"
    return {**release_notifications.visible_state(data,pages),"scan_schedule":"twice_daily" if manual else "every_two_hours"}

@functools.lru_cache(maxsize=65536)
def random_discover_keys(title):
    # Conservative title-only exclusion: a different edition/volume of an
    # already owned title is not a fresh recommendation. Include article and
    # common library folder suffix variants, even with uncertain publisher.
    title=str(title or '').strip()
    clean,_=comicvine.clean_series(title)
    clean=re.sub(r'\s*\((?:18|19|20)\d{2}[^)]*\)\s*$','',clean)
    clean=re.sub(r'\s*\[(?:Collection|Extras|Annual)\]\s*$','',clean,flags=re.I)
    clean,_=comicvine.clean_series(clean)
    values=[title,clean,re.sub(r'^the\s+','',clean,flags=re.I)]
    return frozenset(filter(None,map(comicvine.title_key,set(values))))

def pick_random_discover(c,owned,excluded):
    # Entirely local, bounded query; the result doesn't assert download availability.
    keys=set().union(*(random_discover_keys(t) for t in owned)) if owned else set()
    excluded=set(excluded)
    if excluded:
        for row in c.execute('SELECT name FROM series WHERE id IN ('+','.join('?' for _ in excluded)+')',tuple(excluded)):
            keys.update(random_discover_keys(row[0]))
    rows=c.execute("""SELECT id,name,publisher,year,year_ended,current,issue_count FROM series
        WHERE year_uncertain=0 AND year BETWEEN 1800 AND 2100
        AND issue_count>=2 AND length(name) BETWEEN 3 AND 100 AND length(publisher)>0
        ORDER BY RANDOM() LIMIT 512""")
    for v in rows:
        if v['id'] in excluded or not random_discover_keys(v['name']).isdisjoint(keys):continue
        return {'id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],
                'end_year':v['year_ended'],'current':bool(v['current']),'issue_count':v['issue_count']}
    return None

def pick_ready_discover(feed,owned,excluded):
    # Prefer real cached releases with a known direct link and zero ownership.
    # This is a listing-level check, not a test of an upstream file transfer.
    import random
    keys=set().union(*(random_discover_keys(t) for t in owned)) if owned else set()
    candidates={}
    for x in feed.get('items',[])+feed.get('extras',[]):
        if x.get('local') or x.get('issue_owned'):continue
        if x.get('kind')=='bundle':
            coverage=x.get('bundle_coverage') or {}
            spec=source_releases.bundle_range(x)
            if not spec or x.get('bundle_ready') is not True or coverage.get('owned')!=0 or not coverage.get('missing'):continue
            title=spec['title'];year=spec['year'];end=spec.get('end_year');count=coverage['total']
        else:
            identity=x.get('series_identity') or {};check=x.get('source_check') or {}
            if check.get('state')!='matched' or not identity.get('title'):continue
            title=identity['title'];year=identity.get('start_year');end=None;count=(x.get('series_count') or {}).get('count')
        title_keys=random_discover_keys(title)
        if not title_keys or not title_keys.isdisjoint(keys):continue
        key=comicvine.title_key(title)
        ident=1000000000+int(hashlib.sha256(key.encode()).hexdigest()[:8],16)
        if ident in excluded:continue
        item={'id':ident,'title':title,'publisher':x.get('publisher'),'start_year':year,
              'end_year':end,'issue_count':count,'release':x}
        old=candidates.get(key)
        if not old or (x.get('listed') or 0)>(old['release'].get('listed') or 0):candidates[key]=item
    return random.choice(list(candidates.values())) if candidates else None

def random_discover(exclude=''):
    if not gcd_local.ready():return {'item':None,'message':'Local GCD catalog is not installed.'}
    excluded={int(v) for v in str(exclude).split(',')[:40] if re.fullmatch(r'\d{1,10}',v)}
    with db() as c:owned=[r[0] for r in c.execute('SELECT series FROM series_stats')]
    owned.extend(s for p,s in source_releases.registrations().values())
    owned.extend(t.get('series','') for t in new_series.tracked())
    snapshot_at,snapshot=RANDOM_FEED_SNAPSHOT
    # Use the already-computed feed from the normal Discover refresh/background
    # scan. No concurrent full catalog scans triggered by repeated shuffles.
    ready=None
    if snapshot and time.monotonic()-snapshot_at<180:
        consumed=set(downloads.blocked_bundle_pages())|set(downloads.processed_bundle_pages())
        ready={**snapshot,'extras':[x for x in snapshot.get('extras',[]) if downloads.bundle_key(x['page']) not in consumed]}
    item=pick_ready_discover(ready,owned,excluded) if ready else None
    if item:return {'item':item,'source':'Cached release listing','message':None}
    c=gcd_local.conn()
    try:item=pick_random_discover(c,owned,excluded)
    finally:c.close()
    return {'item':item,'source':gcd_local.SOURCE,'snapshot':gcd_local.SNAPSHOT,
            'message':None if item else 'No new catalog suggestion in this sample. Try shuffling again.'}

def discover_entry(page):
    raw=source_releases.lookup_item(page)
    if not raw or raw.get('kind','issue')!='issue':return None
    data=source_feed({'updated':int(time.time()),'items':[raw],'extras':[]})
    return data['items'][0] if data['items'] else None

def discover_search(query,start=1):
    result=source_releases.search(query,start)
    data=source_feed({'updated':int(time.time()),'items':[i for i in result['items'] if i['kind']=='issue'],'extras':[i for i in result['items'] if i['kind']=='bundle']})
    status=source_releases.bundle_status()
    processed=set(downloads.processed_bundle_pages())
    shown={i['page'] for i in data['extras']}
    states=source_releases.bundle_catalog_states()
    eligible=[i for i in result['items'] if source_releases.recent_bundle(i) and source_releases.small_bundle(i) and not downloads.bundle_is_blocked(i['page']) and downloads.bundle_key(i['page']) not in processed and i['page'] not in shown]
    pending=sum(i['page'] not in status or BUNDLE_BACKGROUND_CV and status.get(i['page'])=='matched' and states.get(i['page'],{}).get('state') not in ('unavailable','incomplete') for i in eligible)
    # Not actionable download cards: explicit search-only lookup controls.
    lookup=[]
    if not BUNDLE_BACKGROUND_CV:
        for i in eligible:
            if status.get(i['page'])!='matched':continue
            plan=bundle_download_plan({**i,'publisher':source_bundle_publisher(i) or bundle_publisher_hint(i)},states)
            if plan and plan['missing']==0:continue
            lookup.append({'page':i['page'],'title':i['title'],'year':i['year']})
    unavailable=sum(1 for i in result['items'] if i.get('kind')=='bundle' and
                    (not source_releases.recent_bundle(i) or not source_releases.small_bundle(i) or status.get(i['page'])=='unavailable' or downloads.bundle_is_blocked(i['page'])))
    message=result.get('message')
    if unavailable and not message:
        message=f'{unavailable} matching bundle listing'+('s' if unavailable!=1 else '')+' hidden: older than 12 months, unsupported archive type, inaccessible link or no verified direct archive.'
    return {**result,'items':data['items']+data['extras'],'pending_bundles':pending,'lookup_bundles':lookup,'message':message,'unavailable_bundles':unavailable}

def recently_added_series():
    # Registration and actual successful filing events, never publication year
    # or folder mtime. Older imported series without provenance sort last.
    recent=new_series.recent_additions()
    for j in downloads.list_jobs():
        if j.get('status')!='complete' or not j.get('filed') or not j.get('finished'):continue
        t=j.get('target') or {};key=(t.get('publisher'),t.get('series'))
        if all(key):recent[key]=max(recent.get(key,0),float(j['finished']))
    # Existing zero-file registrations predate the precise timestamp table.
    with db() as c:
        pending={(r[0],r[1]) for r in c.execute('SELECT publisher,series FROM series_stats WHERE file_count=0')}
    for item in new_series.following():
        key=(item['publisher'],item['series'])
        if key in pending and key not in recent:
            try:
                at=time.mktime(time.strptime(item['followed_on'],'%Y-%m-%d'))
                # If first daily check is still scheduled for the next day,
                # next_at preserves the registration time to the second.
                due=item.get('next_at')
                if due and not item['backfill'] and time.strftime('%Y-%m-%d',time.localtime(due-86400))==item['followed_on']:at=due-86400
                recent[key]=at
            except (TypeError,ValueError):pass
    return recent

def available_missing_counts():
    """Use only saved exact source matches and currently cached issue metadata."""
    saved={}
    with new_series.conn() as c:
        for r in c.execute("SELECT publisher,series,number FROM source_checks WHERE state='matched'"):
            saved.setdefault((r['publisher'],r['series']),set()).add(r['number'])
    feed={}
    for i in source_feed()['items']:
        if i['local'] and (i['source_check'] or {}).get('state')=='matched':
            key=(i['local']['publisher'],i['local']['series'])
            feed.setdefault(key,[]).append(i)
    available={}
    for pub,series in saved.keys()|feed.keys():
        with db() as c:
            rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
        result=series_gap_result(pub,series,rows,cached_only=True)
        if result.get('state')!='matched':continue
        missing={i['number']:i for i in result['missing']}
        matches=set(missing)&saved.get((pub,series),set())
        for i in feed.get((pub,series),[]):
            issue=missing.get(i['number'])
            if issue and any(str(issue.get(k) or '')[:4]==str(i['year']) for k in ('date','store_date')):
                # Exact issue number and matching year in verified local series metadata.
                matches.add(i['number'])
        if matches:available[(pub,series)]=len(matches)
    return available

DISCOVERY_STATE={'refreshing':False,'error':None}
AUTO_WAKE=threading.Event();BULK_WAKE=threading.Event();SOURCE_QUEUE_LOCK=threading.Lock()
def discovery_loop():
    while True:
        try:
            if new_series.last_updated() < time.time()-6*3600:
                with comicvine.connection() as c:used=c.execute('SELECT count(*) FROM calls WHERE at>?',(int(time.time())-3600,)).fetchone()[0]
                if used<48 and not comicvine.cache_get('provider','pause'):
                    DISCOVERY_STATE.update(refreshing=True,error=None)
                    count=new_series.refresh();logging.info('New series feed refreshed: %s',count)
        except Exception:
            DISCOVERY_STATE['error']='Comic Vine discovery is temporarily unavailable; saved results retained.'
            logging.exception('New series metadata refresh deferred')
        finally:DISCOVERY_STATE['refreshing']=False
        time.sleep(300)
def register_new_series(vid, verified=None,followed=True,queue_metadata=True,explicit_add=False):
    if not isinstance(vid,int) and not (verified and isinstance(vid,str) and vid=='gcd:'+str(verified.get('gcd_id'))):raise ValueError('Invalid series ID')
    v=verified or new_series.candidate(vid)
    if not v or v.get("id")!=vid:raise ValueError('Series not in verified discovery feed')
    # The existing settings switch controls new adds; no retroactive bulk changes.
    backfill=bool(explicit_add and followed and new_series.settings()['auto_backfill'])
    if backfill:v={**v,'backfill_known_on_add':True}
    if not INDEX_LOCK.acquire(timeout=10):raise ValueError('Index is busy')
    try:
        existing=next((x for x in new_series.tracked() if x['id']==vid),None)
        if existing:
            result={'publisher':existing['publisher'],'series':existing['series'],'added':True}
            if backfill and v.get('gcd_id'):result.update(queue_existing_catalog_backfill(existing['publisher'],existing['series'],v))
            return result
        pub_candidates=[x.name for x in ROOT.iterdir() if x.is_dir() and not x.is_symlink() and comicvine.publisher(x.name)==comicvine.publisher(v['publisher'])]
        # First reuse a uniquely verified existing series across equivalent
        # publisher folder spellings. If there is no existing series, prefer
        # the exact catalog publisher folder; never merge or move aliases.
        with db() as c:
            owned=[(r['publisher'],r['series']) for r in c.execute('SELECT publisher,series FROM series_stats WHERE start_year=?',(v['start_year'],)) if r['publisher'] in pub_candidates and comicvine.title_key(comicvine.clean_series(r['series'])[0])==comicvine.title_key(v['title'])]
        if len(owned)==1:
            result={'publisher':owned[0][0],'series':owned[0][1],'added':True}
            if backfill and v.get('gcd_id'):result.update(queue_existing_catalog_backfill(*owned[0],v))
            return result
        if owned:raise ValueError('Multiple existing series match')
        # A catalog publisher may contain a slash as typography (AAM/Markosia).
        # Use an exact verified canonical alias or a safe single path component.
        canonical_label={'aammarkosia':'Markosia Publishing'}.get(comicvine.norm(v['publisher']),re.sub(r'\s*[/\\\\]\s*',' - ',v['publisher']))
        exact=[p for p in pub_candidates if p.casefold() in (v['publisher'].casefold(),canonical_label.casefold())]
        if len(exact)==1:pub=exact[0]
        elif len(pub_candidates)>1:raise ValueError('Publisher folder is ambiguous')
        else:pub=pub_candidates[0] if pub_candidates else canonical_label
        if pathlib.Path(pub).name!=pub or not pub or pub.startswith('.') or chr(92) in pub or len(pub.encode())>190:raise ValueError('Unsafe publisher name')
        publisher_path=ROOT/pub
        if publisher_path.is_symlink():raise ValueError('Unsafe publisher folder')
        publisher_path.mkdir(exist_ok=True)
        series=new_series.folder_name(v)
        path=ROOT/pub/series
        if path.exists() or path.is_symlink():raise ValueError('Series folder already exists; cannot verify identity')
        if path.parent.resolve()!=path.parent or ROOT not in path.parent.parents:raise ValueError('Unsafe publisher path')
        path.mkdir()
        try:new_series.add(vid,pub,series,v,followed=followed)
        except Exception:path.rmdir();raise
        with sqlite3.connect(DB,timeout=10) as c:add_tracked_placeholders(c)
        new_series.note_recent_addition(pub,series)
        # Newly added series have priority over historic coverage and poster enrichment.
        if queue_metadata:enqueue_page_lookup(pub,series,priority=2)
        if followed:AUTO_WAKE.set()
        # Only explicit new registrations initiate the existing durable queue;
        # no new download or link request is made in the HTTP handler.
        queued=0
        if backfill:
            try:queued=queue_verified_add_backfill(pub,series,v)
            except (ValueError,OSError,sqlite3.Error):logging.info('New series backfill will resume in the ordinary automatic worker')
        return {'publisher':pub,'series':series,'added':True,'queued':queued,'backfill':backfill}
    finally:INDEX_LOCK.release()
def resolve_release_volume(item):
    # Match the listing's exact title, publisher, issue number and release year.
    # The release year is not necessarily the series start year.
    title=item['title']; number=comicvine.number(item['number']); year=int(item['year'])
    if not number:raise ValueError('Invalid issue number')
    aliases={'dynamite':'dynamiteentertainment','idw':'idwpublishing','madcave':'madcavestudios','archie':'archiecomics','boom':'boomstudios','fantagraphicsbooks':'fantagraphics','titan':'titancomics'}
    def pubkey(name):
        k=comicvine.publisher(name);return aliases.get(k,k)
    gcd=item.get('gcd_metadata') or {}
    publisher=item.get('publisher') or gcd.get('publisher')
    publishers={pubkey(publisher)} if publisher else {pubkey(t) for t in item['tags']} & new_series.ENGLISH
    normalized=comicvine.norm(title)
    if not comicvine.LOCK.acquire(timeout=18):raise comicvine.Temporary('Metadata provider busy')
    try:
        volumes=comicvine.volume_search(title,publisher)
        # Some release labels repeat the release year in the series title.
        # Only try the shorter exact title after a miss; still verify issue/year/publisher.
        base_title=re.sub(r'\s+(?:\('+str(year)+r'\)|'+str(year)+r')\s*$','',title).strip()
        if not volumes and base_title and base_title!=title:
            volumes=comicvine.volume_search(base_title,publisher)
        if not volumes and re.match(r'(?i)^the\s+',title):
            volumes=comicvine.volume_search(re.sub(r'(?i)^the\s+','',title),publisher)
        candidates=[]
        for v in volumes:
            pub=(v.get('publisher') or {}).get('name')
            if not pub or (publishers and pubkey(pub) not in publishers):continue
            if not publishers and pubkey(pub) not in new_series.ENGLISH:continue
            try:sy=int(v.get('start_year'))
            except (TypeError,ValueError):continue
            if sy>year+1 or (number=='1' and abs(sy-year)>1):continue
            if gcd and (sy!=gcd['start_year'] or pubkey(pub)!=pubkey(gcd['publisher'])):continue
            candidates.append(v)
        if not candidates:raise ValueError('No matching series metadata found. Try again when metadata is available.')
        matches=[]
        for v in candidates:
            def matching_issues(issues):
                def correct_year(i):
                    # Newly listed annuals can carry next year's cover date.
                    # Do not match last year's annual to this year's explicit
                    # release label merely because the cover year agrees.
                    if number=='1' and release_year_title_key(title,year) and '0day' in {comicvine.norm(t) for t in item.get('tags',[])} and item.get('listed'):
                        store=gcd_local.valid_date(i.get('store_date'))
                        if store:
                            try:
                                sold=time.mktime(time.strptime(store,'%Y-%m-%d'))
                                if abs(item['listed']-sold)>120*86400:return False
                            except ValueError:pass
                    return any(str(i.get(k) or '')[:4]==str(year) for k in ('store_date','cover_date'))
                return [i for i in issues if (i.get('volume') or {}).get('id')==v['id'] and comicvine.number(i.get('issue_number'))==number and correct_year(i)]
            issues=comicvine.cache_get('series-issues',str(v['id']))
            exact=matching_issues(issues or [])
            # A cached catalog may predate a new issue. Query only its number.
            if not exact:
                lookup_key=f"{v['id']}:{number}:{year}"
                found=comicvine.cache_get('discover-exact-issue-v1',lookup_key)
                if found is None:
                    result=comicvine.request('issues',{'filter':f"volume:{v['id']},issue_number:{number}",'field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100},publisher_name=(v['publisher'] or {}).get('name'))
                    found=matching_issues(result.get('results',[]))
                    comicvine.cache_put('discover-exact-issue-v1',lookup_key,found,86400 if found else 3600)
                exact=matching_issues(found)
            if exact:matches.append(v)
        if len(matches)!=1:raise ValueError('No unique publisher, series and issue-year match found.' if not matches else 'More than one series matches this release; no folder was created.')
        v=matches[0]
        return dict(id=v['id'],title=v['name'],publisher=v['publisher']['name'],start_year=int(v['start_year']),release='',cover='',count=int(v.get('count_of_issues') or 0),volume=v)
    finally:comicvine.LOCK.release()

def source_metadata_loop():
    # Independent metadata-only lookup; never add or download anything.
    while True:
        try:
            with comicvine.connection() as c:used=c.execute('SELECT count(*) FROM calls WHERE at>?',(int(time.time())-3600,)).fetchone()[0]
            if used>=SCAN_BACKGROUND_LIMIT or comicvine.cache_get('provider','pause'):
                time.sleep(30);continue
            saved=source_releases.metadata()
            items=[i for i in source_feed()['items'] if not i['local'] and not i['candidate'] and i['page'] not in saved]
            if not items:time.sleep(30);continue
            # Save remaining allowance for unknown releases rather than known GCD estimates.
            if used>=comicvine.HISTORICAL_LIMIT:
                items=[i for i in items if not i.get('series_count')]
                if not items:time.sleep(30);continue
            items.sort(key=lambda i:(bool(i.get('series_count')),i['listed']*-1))
            item=items[0]
            try:
                value=resolve_release_volume(item)
                source_releases.save_metadata(item['page'],'matched',value)
            except ValueError:
                source_releases.save_metadata(item['page'],'unmatched')
            except (comicvine.Temporary,OSError,sqlite3.Error):
                time.sleep(30)
        except Exception:
            logging.exception('Release metadata count deferred');time.sleep(30)

def register_local_release(item,explicit_add=False):
    # Only a unique exact GCD issue or a current series with the verified
    # preceding numbered issue in the snapshot is eligible for this fallback.
    alias=single_alias_catalog(item.get('publisher'),item.get('title'),item.get('number'),item.get('year'))
    if alias:
        verified,_=alias
        item={**item,'title':verified['title'],'gcd_metadata':verified}
    match=gcd_local.release_count(item)
    if not match:return None
    gid=match['gcd_id'];vid='gcd:'+str(gid)
    # Never overwrite an existing CV volume or rename the user's files.
    v=dict(id=vid,gcd_id=gid,title=match['title'],publisher=match['publisher'],start_year=int(match['start_year']),release='',cover='',count=match['count'],volume=None,release_issue={k:item[k] for k in ('number','year','listed','page')})
    return register_new_series(vid,verified=v,explicit_add=explicit_add)

# Verified publication exceptions: explicitly scoped to publisher, listing year,
# title, issue, and GCD ID. Never rewrite titles based on fuzzy similarity.
SNAPSHOT_ONE_SHOTS={
    ('DC','batmanriddlerandtheriddlefactory',1995,'1'):(5227,1995,'1995-06-01','https://www.comics.org/issue/56308/'),
    ('DC','absolutebatmanbeyondarkm',2026,'1'):(242211,2027,'2026-12-16','https://www.dc.com/comics/absolute-batman-2024/absolute-batman-beyond-ark-m-2026-1'),
}

@functools.lru_cache(maxsize=1)
def snapshot_owned_identities(inode,mtime,size):
    # Rebuild when the existing catalog index is replaced or changed.
    owned=set();series_names={}
    with db() as c:
        for row in c.execute("SELECT publisher,series,title,year FROM comics WHERE lower(publisher) IN ('marvel','marvel comics','dc','dc comics')"):
            r=dict(row);series=r['series']
            if series not in series_names:series_names[series]=comicvine.clean_series(series)
            base,start_year=series_names[series]
            identity=catalog_snapshot.local_identity(r,base)
            if identity and start_year and identity[3]>=start_year:owned.add(identity)
    return frozenset(owned)

@functools.lru_cache(maxsize=1)
def actionable_catalog_groups(snapshot_path,snapshot_stamp,gcd_stamp):
    # Precompute once per snapshot revision using only local GCD and indexed listings.
    _,groups=catalog_snapshot.load_snapshot(snapshot_path,snapshot_stamp)
    wanted={}
    for g in groups:
        if not g['grouped']:continue
        wordkey=(comicvine.norm(g['title']),catalog_snapshot.title_words(g['title']),g['category'])
        for r in g['rows']:
            if r['number']:
                wanted.setdefault(wordkey,{}).setdefault((r['number'],g['year']),set()).add((g['category'],catalog_snapshot.exact_title(g['title']),g['year']))
    found={};volumes={}
    norms={k[0] for k in wanted}
    with gcd_local.conn() as c:
        for v in c.execute("SELECT id,name,normalized,publisher,year FROM series WHERE year_uncertain=0"):
            if v['normalized'] not in norms:continue
            cat=catalog_snapshot.publisher_category(v['publisher']) or 'Other'
            targets=wanted.get((v['normalized'],catalog_snapshot.title_words(v['name']),cat))
            if not targets:continue
            volumes[v['id']]=(v['id'],v['name'],v['publisher'],v['year'])
            for i in c.execute('SELECT number,key_date,on_sale_date,on_sale_uncertain FROM issue WHERE series_id=?',(v['id'],)):
                dates=[gcd_local.valid_date(i['key_date'])]
                if not i['on_sale_uncertain']:dates.append(gcd_local.valid_date(i['on_sale_date']))
                for year in {int(date[:4]) for date in dates if date and int(date[:4])>=v['year']}:
                    for n in gcd_local.issue_numbers(i['number']):
                        for key in targets.get((n,year),()):found.setdefault(key,set()).add(v['id'])
        for g in groups:
            if not g['grouped']:continue
            ex=SNAPSHOT_ONE_SHOTS.get((g['category'],comicvine.norm(g['title']),g['year'],'1'))
            if ex and any(r['number']=='1' for r in g['rows']):
                v=c.execute('SELECT id,name,publisher,year,issue_count FROM series WHERE id=? AND year=? AND year_uncertain=0',(ex[0],ex[1])).fetchone()
                if v and v['issue_count']==1 and catalog_snapshot.publisher_category(v['publisher'])==g['category']:
                    found[(g['category'],catalog_snapshot.exact_title(g['title']),g['year'])]={v['id']}
                    volumes[v['id']]=(v['id'],v['name'],v['publisher'],v['year'])
    return {k:volumes[next(iter(ids))] for k,ids in found.items() if len(ids)==1}

@functools.lru_cache(maxsize=1)
def snapshot_group_ownership(snapshot_path,snapshot_stamp,gcd_stamp,inode,mtime,size):
    ready=actionable_catalog_groups(snapshot_path,snapshot_stamp,gcd_stamp)
    wanted={(gcd_local.publisher(v[2]),comicvine.title_key(v[1]),v[3]) for v in ready.values()}
    folders={};owned={}
    with db() as c:
        for r in c.execute('SELECT publisher,series,start_year FROM series_stats'):
            key=(gcd_local.publisher(r['publisher']),comicvine.title_key(comicvine.clean_series(r['series'])[0]),r['start_year'])
            if key in wanted:folders.setdefault(key,[]).append((r['publisher'],r['series']))
        for key,choices in folders.items():
            if len(choices)!=1:continue
            pub,series=choices[0];nums=set()
            for r in c.execute('SELECT publisher,series,title,year FROM comics WHERE publisher=? AND series=?',(pub,series)):
                ident=comicvine.identity(dict(r),{})
                if ident and ident[1]==comicvine.publisher(pub) and ident[2]==key[2] and comicvine.title_key(ident[0])==key[1]:nums.add(ident[3])
            owned[key]=frozenset(nums)
    return {k:owned.get((gcd_local.publisher(v[2]),comicvine.title_key(v[1]),v[3]),frozenset()) for k,v in ready.items()}

@functools.lru_cache(maxsize=1)
def snapshot_library_membership(snapshot_path,snapshot_stamp,gcd_stamp,inode,mtime,size):
    ready=actionable_catalog_groups(snapshot_path,snapshot_stamp,gcd_stamp)
    # The release year of a listing is not the volume start year. Match the
    # exact resolved publisher, canonical title and start year across all years.
    folders={};by_gid={}
    with db() as c:
        for r in c.execute('SELECT publisher,series,start_year FROM series_stats'):
            ident=(gcd_local.publisher(r['publisher']),comicvine.title_key(comicvine.clean_series(r['series'])[0]),r['start_year'])
            folders.setdefault(ident,set()).add((r['publisher'],r['series']))
    for item in new_series.tracked():
        val=item['value'];f=(item['publisher'],item['series'])
        if val.get('gcd_id'):by_gid.setdefault(val['gcd_id'],set()).add(f)
        ident=(gcd_local.publisher(val.get('publisher') or item['publisher']),comicvine.title_key(val.get('title')),val.get('start_year'))
        folders.setdefault(ident,set()).add(f)
    result={}
    for k,v in ready.items():
        ident=(gcd_local.publisher(v[2]),comicvine.title_key(v[1]),v[3])
        choices=folders.get(ident,set())|by_gid.get(v[0],set())
        if choices:
            # Ambiguous existing folders still mean the volume exists; do not
            # advertise Add. Only provide an Open target for one unique folder.
            result[k]=next(iter(choices)) if len(choices)==1 else None
    return result

SNAPSHOT_PUBLISHER_RECENT={
    210490:('29','2026-12-23','https://imagecomics.com/comics/releases/feral-29'),
    226062:('18','2026-12-23','https://imagecomics.com/comics/releases/ghost-pepper-18'),
}
def snapshot_recent_value(value):
    extra=SNAPSHOT_PUBLISHER_RECENT.get(value.get('gcd_id'))
    if not extra:return value
    n,date,url=extra
    return {**value,'release_issue':{'number':n,'year':int(date[:4]),'listed':int(time.mktime(time.strptime(date,'%Y-%m-%d'))),'source_url':url}}

def existing_catalog_value(pub,series,gid):
    if not gcd_local.ready():return None
    with gcd_local.conn() as c:
        v=c.execute('SELECT * FROM series WHERE id=? AND year_uncertain=0',(gid,)).fetchone()
    base,year=comicvine.clean_series(series)
    if not v or int(v['year'])!=year or gcd_local.publisher(v['publisher'])!=gcd_local.publisher(pub) or comicvine.title_key(base)!=comicvine.title_key(v['name']):return None
    value={'gcd_id':gid,'title':v['name'],'publisher':v['publisher'],'start_year':v['year']}
    return snapshot_recent_value(value)

def queue_existing_catalog_backfill(pub,series,value):
    # The selected listing already resolved the exact GCD volume; validate the
    # existing folder before scheduling checks. Do not change its follow flags.
    checked=existing_catalog_value(pub,series,value['gcd_id'])
    if not checked:return {'queued':0,'backfill':True,'message':'Existing volume needs verification.'}
    value=snapshot_recent_value({**value,**checked})
    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
    if len(rows)>10000:return {'queued':0,'backfill':True,'message':'Library coverage needs review.'}
    gaps=gcd_local.registered_gaps(value,rows)
    if not actionable_add_gaps(value,gaps):return {'queued':0,'backfill':True,'message':'Existing issues need identity review.'}
    due=[i['number'] for i in gaps['missing'] if released_issue(i) and auto_issue_due(pub,series,i['number'],int(time.time()))]
    count=new_series.bulk_add(pub,series,due,origin='catalog-add:'+str(value['gcd_id']))
    if count:BULK_WAKE.set()
    remaining=len([i for i in gaps['missing'] if released_issue(i)])
    return {'queued':count,'backfill':True,'known_missing':remaining,'message':f'{count} missing issues queued for link checks' if count else 'No additional issues to queue' if remaining else 'All verified issues already owned'}

def add_snapshot_series(d):
    title=d.get('title');category=d.get('category');year=d.get('year')
    if not isinstance(title,str) or len(title)>300:raise ValueError('Invalid catalog title.')
    path=DATA/'catalog-snapshot.sqlite3'
    n=catalog_snapshot.selected_issue(path,title,category,d.get('number'),year)
    numbers=catalog_snapshot.group_numbers(path,title,category,year) if d.get('group') is True else {n}
    if not gcd_local.ready():raise ValueError('Offline GCD metadata is unavailable.')
    # Match words, publisher, numbered issue and publication year. For the
    # group action consider all listed numbers instead of only the newest.
    with gcd_local.conn() as c:
        exception=SNAPSHOT_ONE_SHOTS.get((category,comicvine.norm(title),year,n))
        release=None
        if exception:
            gid,canonical_year,date,url=exception
            v=c.execute("SELECT * FROM series WHERE id=? AND year=? AND year_uncertain=0",(gid,canonical_year)).fetchone()
            if not v or catalog_snapshot.publisher_category(v['publisher'])!=category or v['issue_count']!=1:raise ValueError('Verified one-shot metadata is unavailable.')
            release={'number':n,'year':year,'listed':int(time.mktime(time.strptime(date,'%Y-%m-%d'))),'source_url':url}
            matches={gid:v}
        else:
            candidates=c.execute("SELECT * FROM series WHERE normalized=? AND year_uncertain=0 AND year<=?",(comicvine.norm(title),year)).fetchall()
            matches={}
            for v in candidates:
                if catalog_snapshot.title_words(v['name'])!=catalog_snapshot.title_words(title):continue
                cat=catalog_snapshot.publisher_category(v['publisher'])
                if category in ('Marvel','DC') and cat!=category:continue
                if category=='Other' and cat:continue
                for i in c.execute("SELECT number,key_date,on_sale_date,on_sale_uncertain FROM issue WHERE series_id=?",(v['id'],)):
                    if not numbers.intersection(gcd_local.issue_numbers(i['number'])):continue
                    dates=[gcd_local.valid_date(i['key_date'])]
                    if not i['on_sale_uncertain']:dates.append(gcd_local.valid_date(i['on_sale_date']))
                    if any(x and int(x[:4])==year for x in dates):matches[v['id']]=v
        if len(matches)!=1:raise ValueError('No unique offline series match. Try a specific issue or use Releases.')
        v=next(iter(matches.values()));gid=v['id'];vid='gcd:'+str(gid)
        count=len({num for row in c.execute('SELECT number FROM issue WHERE series_id=?',(gid,)) for num in [gcd_local.issue_numbers(row['number'])[0]] if num})
        value=dict(id=vid,gcd_id=gid,title=v['name'],publisher=v['publisher'],start_year=int(v['year']),release='',cover='',count=1 if release else count,volume=None)
        if release:value['release_issue']=release
        value=snapshot_recent_value(value)
    result=register_new_series(vid,verified=value,followed=True,queue_metadata=False,explicit_add=True)
    if not result.get('queued') and not result.get('known_missing'):
        with db() as c:rows=[dict(r) for r in c.execute('SELECT publisher,series,title,year FROM comics WHERE publisher=? AND series=?',(result['publisher'],result['series']))]
        present={ident[3] for row in rows if (ident:=comicvine.identity(row,{}))}
        if numbers and numbers<=present:result.update(known_missing=0,message='All indexed issues already owned')
    return result

@comicvine.discovery_request
def match_and_add_release(page):
    item=discover_entry(page)
    if not item:raise ValueError('Listing is no longer in the release feed.')
    if item['local']:
        local=item['local']
        source_releases.register(page,local['publisher'],local['series'])
        return dict(publisher=local['publisher'],series=local['series'],added=True)
    variant=known_first_issue_variant(item,new_series.feed())
    if variant:
        result=register_new_series(variant['id'],verified=variant,explicit_add=True)
        source_releases.register(page,result['publisher'],result['series']);return result
    if item['candidate'] and item['number']=='1':
        result=register_new_series(item['candidate']['id'],explicit_add=True);source_releases.register(page,result['publisher'],result['series']);return result
    v=(source_releases.metadata().get(page) or {}).get('value')
    if not v:
        local=register_local_release(item,explicit_add=True)
        if local:
            source_releases.register(page,local['publisher'],local['series']);return local
        try:
            v=resolve_release_volume(item)
            source_releases.save_metadata(page,'matched',v)
        except (comicvine.Temporary,OSError,sqlite3.Error,ValueError) as exc:
            if os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))!='1':
                if isinstance(exc,ValueError):
                    message=str(exc)
                    logging.info('Discover metadata match declined: %s #%s: %s',item['title'],item['number'],message)
                    # When a brand-new, clearly titled first issue has no
                    # catalog entry yet, keep its actual listing as partial
                    # metadata. Never invent a CV volume ID or merge with an
                    # ambiguous existing series. Reconcile in the normal queue.
                    if message.startswith('No matching series metadata found') and comicvine.number(item['number'])=='1' and item.get('publisher'):
                        with db() as c:
                            same=[r for r in c.execute('SELECT publisher,series FROM series_stats') if comicvine.publisher(r['publisher'])==comicvine.publisher(item['publisher']) and comicvine.title_key(comicvine.clean_series(r['series'])[0])==comicvine.title_key(item['title'])]
                        if not same:
                            target=selected_release_target(item)
                            enqueue_page_lookup(target['publisher'],target['series'],priority=2)
                            return {'publisher':target['publisher'],'series':target['series'],'added':True,'source_only':True}
                    raise
                if isinstance(exc,comicvine.Temporary):
                    reason=str(exc)
                    if reason=='Comic Vine lookup budget reached':
                        minutes=max(1,int((cv_retry_at(comicvine.HOUR_LIMIT)-time.time()+59)//60))
                        message=f'Comic Vine lookup limit reached. Retry in about {minutes} minutes.'
                    elif reason=='Metadata provider busy':
                        message='Comic Vine metadata lookup is busy. Try again shortly.'
                    elif reason in ('Comic Vine key missing','Comic Vine key invalid'):
                        message=reason+'. Check API settings.'
                    else:message='Comic Vine metadata temporarily unavailable. Try again later.'
                else:message='Local metadata lookup failed. Try again later.'
                logging.info('Discover metadata match deferred: %s #%s: %s',item['title'],item['number'],message)
                raise ValueError(message) from None
            # Preserve the verified source title and publisher; no invented volume ID or start date.
            target=selected_release_target(item)
            return {'publisher':target['publisher'],'series':target['series'],'added':True,'source_only':True}
    # If the authoritative lookup finds an existing volume, open it instead of duplicating.
    with db() as c:
        owned=[dict(r) for r in c.execute('SELECT publisher,series,start_year FROM series_stats WHERE start_year=?',(v['start_year'],)) if comicvine.publisher(r['publisher'])==comicvine.publisher(v['publisher']) and comicvine.norm(comicvine.clean_series(r['series'])[0])==comicvine.norm(v['title'])]
    if len(owned)==1:
        source_releases.register(page,owned[0]['publisher'],owned[0]['series']);return dict(publisher=owned[0]['publisher'],series=owned[0]['series'],added=True)
    if len(owned)>1:raise ValueError('Multiple existing folders match; no duplicate was created.')
    result=register_new_series(v['id'],verified=v,explicit_add=True)
    source_releases.register(page,result['publisher'],result['series'])
    return result

@comicvine.discovery_request
def discover_issue_details(page):
    item=discover_entry(page)
    if not item:raise ValueError('Issue no longer in Discover.')
    cached=comicvine.cache_get('discover-issue-description',page)
    if cached is not None:return cached
    result={'title':'','description':'','source':None}
    if item.get('gcd_metadata') and gcd_local.ready():
        with gcd_local.conn() as c:
            r=c.execute('SELECT title FROM issue WHERE id=?',(item['gcd_metadata']['issue_id'],)).fetchone()
        if r and r['title']:result.update(title=r['title'],source='Grand Comics Database')
    if not comicvine.KEY.is_file():return result
    try:
        v=(source_releases.metadata().get(page) or {}).get('value')
        if not v:
            v=resolve_release_volume(item)
            source_releases.save_metadata(page,'matched',v)
        if not isinstance(v.get('id'),int):return result
        with comicvine.LOCK:
            fetched=comicvine.request('issues',{'filter':f"volume:{v['id']},issue_number:{item['number']}",'field_list':'id,name,issue_number,description,cover_date,store_date,volume','limit':25},publisher_name=v['publisher'])
        matches=[i for i in fetched.get('results',[]) if (i.get('volume') or {}).get('id')==v['id'] and comicvine.number(i.get('issue_number'))==comicvine.number(item['number']) and any(str(i.get(k) or '')[:4]==str(item['year']) for k in ('store_date','cover_date'))]
        if len(matches)!=1:return result
        class Plain(HTMLParser):
            def __init__(self):super().__init__(convert_charrefs=True);self.parts=[]
            def handle_data(self,data):self.parts.append(data)
            def handle_starttag(self,tag,attrs):
                if tag in ('p','br','li','div'):self.parts.append(' ')
        plain=Plain();plain.feed(str(matches[0].get('description') or ''))
        result={'title':matches[0].get('name') or result['title'],'description':' '.join(''.join(plain.parts).split())[:4000],'source':'Comic Vine'}
        comicvine.cache_put('discover-issue-description',page,result,7*86400)
    except (comicvine.Temporary,ValueError,OSError,sqlite3.Error,TypeError,KeyError):pass
    return result

def selected_release_target(item):
    # Resolve a volume from verified metadata already available locally.
    # A single selected release never requires a new Comic Vine lookup.
    page=item['page'];n=comicvine.number(item['number'])
    local=item.get('local')
    if not local:
        saved=(source_releases.metadata().get(page) or {}).get('value')
        if saved:
            local=register_new_series(saved['id'],verified=saved)
        else:
            local=register_local_release(item)
    if not local:
        # The feed identifies the issue even if the volume's start year is unknown.
        # Preserve the actual title, without falsely assigning a volume year.
        title=item['title'].strip()
        pub=item.get('publisher') or 'Unknown publisher'
        def safe_name(v):
            name=re.sub(r'[/\\\x00-\x1f]', '_',v).strip(' .-')
            if not name or len(name.encode())>190:raise ValueError('Unsafe release folder name')
            return name
        pub,series=safe_name(pub),safe_name(title)
        with db() as c:
            candidates=[dict(r) for r in c.execute('SELECT publisher,series FROM series_stats') if comicvine.publisher(r['publisher'])==comicvine.publisher(pub) and comicvine.norm(comicvine.clean_series(r['series'])[0])==comicvine.norm(title)]
        if len(candidates)>1:raise ValueError('Multiple existing volumes match this title; select a series first.')
        if candidates:local=candidates[0]
        else:
            folder=ROOT/pub/series
            if folder.resolve()!=folder or ROOT not in folder.parents:raise ValueError('Unsafe release destination')
            folder.mkdir(parents=True,exist_ok=True)
            local={'publisher':pub,'series':series}
    source_releases.register(page,local['publisher'],local['series'])
    if not INDEX_LOCK.acquire(timeout=10):raise ValueError('Library busy; try again.')
    try:
        with sqlite3.connect(DB,timeout=10) as c:
            added=add_source_placeholder(c,local['publisher'],local['series'],page)
        if added:new_series.note_recent_addition(local['publisher'],local['series'])
    finally:INDEX_LOCK.release()
    return {'publisher':local['publisher'],'series':local['series'],'number':n,'year':str(item['year']),'release_page':page}

def reconcile_test_inbox():
    # Recover previously completed Discover files without re-downloading them.
    if os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))!='1':return
    items=source_feed()['items']
    for j in downloads.list_jobs():
        if j.get('status')!='complete' or j.get('target') or j.get('filed') or j.get('error'):continue
        filename=pathlib.Path(j['filename']).stem
        matches=[]
        for item in items:
            n=comicvine.number(item['number'])
            title=re.sub(r'[/\\\x00-\x1f]', '_', item['title']).strip(' .-')[:120]
            if n and filename==f"{title} Issue {n.zfill(3)} ({item['year']})":matches.append(item)
        if len(matches)!=1:continue
        try:
            target=selected_release_target(matches[0])
            with downloads.LOCK:
                downloads.JOBS[j['id']]['target']=target;downloads.persist()
            result=downloads.retry_filing(j['id'])
            if result.get('filed'):make_index()
        except Exception:logging.warning('Existing release filing deferred')

def safe_release_name(title):
    name=re.sub(r'[/\\\x00-\x1f]', '_',str(title)).strip(' .-')
    if not name or len(name.encode('utf8'))>190:raise ValueError('Unsafe release title')
    return name

def queue_extra_release(item):
    kind=item['kind'];page=item['page']
    if kind=='bundle' and downloads.bundle_is_blocked(page):raise ValueError('Bundle source is blocklisted after a confirmed link failure.')
    if kind=='bundle' and downloads.bundle_is_processed(page):raise ValueError('This exact bundle source has already been processed; missing issues can be checked separately.')
    if kind=='bundle' and item.get('listed') is not None and not source_releases.recent_bundle(item):raise ValueError('Bundle source listing is older than 12 months or its posting date is unknown.')
    if item.get('local'):raise ValueError('Bundle already owned')
    with SOURCE_QUEUE_LOCK:
        plan=bundle_download_plan(item) if kind=='bundle' else None
        if plan and not plan['missing']:raise ValueError('Every issue in this bundle is already owned.')
        if kind=='bundle' and not bundle_download_ready(plan):
            return {'state':'temporary','message':'Bundle metadata is being verified automatically. Download will be enabled once the numbered issues and dates are matched.'},200
        title=safe_release_name(item['title']);name=title+('.zip' if kind=='bundle' else '.cbz')
        target={'kind':kind,'publisher':item.get('publisher') or '', 'series':title,'number':kind,'year':str(item['year']),'release_page':page}
        # Rejections before transfer are not failed file downloads, and must
        # never feed the source blocklist. Record one current lookup outcome
        # per selected listing so the user can see and clear it in History.
        def rejected(state,message):
            state=state if state in ('unmatched','ambiguous','unavailable','temporary') else 'temporary'
            message=str(message or 'Release unavailable.')[:180]
            job=downloads.lookup_failure(name,target,state,message,origin='manual')
            return {**job,'state':state,'message':message},200
        usage=downloads.queue_usage()
        if usage['used']>=usage['capacity']:return {'state':'temporary','message':'Download queue is full. Try again when a transfer finishes.'},200
        result=source_releases.verify_extra(item)
        if result['state']!='matched':return rejected(result['state'],result.get('message'))
        direct=result.get('direct')
        if not direct or not getcomics.safe_dl(direct):return rejected('unavailable','No verified direct archive link.')
        if plan is not None:
            try:
                run=materialize_bundle_plan(plan)
                target.update(publisher=run['publisher'],bundle_run=run)
                source_releases.register(page,run['publisher'],run['series'])
            except ValueError as e:return rejected('ambiguous' if 'ambiguous' in str(e).lower() or 'Multiple' in str(e) else 'temporary',str(e))
        try:job=downloads.enqueue(direct,name,auto_format=kind=='collection',target=target,origin='manual')
        except ValueError as e:
            # Already queued/held or capacity limit are ordinary queue state,
            # not a fresh failure entry.
            if any(x in str(e).lower() for x in ('queue','held','already exists')):return {'state':'temporary','message':str(e)[:180]},200
            return rejected('temporary',str(e))
        job['message']='Bundle queued. Missing issues will be checked after download.' if kind=='bundle' else 'Collection queued.'
        return job,201

def queue_selected_release(page):
    if downloads.bundle_is_blocked(page):raise ValueError('Bundle source is blocklisted after a confirmed link failure.')
    if downloads.bundle_is_processed(page):raise ValueError('This exact bundle source has already been processed; missing issues can be checked separately.')
    # The single-issue download is independent of volume registration.
    # Exact public listing identity is checked by the existing source verifier.
    # Resolve only the selected listing. The reserve has precedence over the
    # RSS/search fallback exactly as in the full Discover feed.
    raw=next((i for i in source_releases.recent_bundle_items() if i['page']==page),None)
    if not raw:raw=source_releases.lookup_item(page)
    if raw and raw.get('kind')=='bundle':
        values=source_feed({'updated':int(time.time()),'items':[],'extras':[raw]})['extras']
        if values:return queue_extra_release(values[0])
    item=discover_entry(page)
    if not item or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',str(item['number'])):raise ValueError('Select a single issue from Discover.')
    with SOURCE_QUEUE_LOCK:
        result=source_releases.verify(page,include_direct=True)
        if result['state']!='matched':
            return {'state':result['state'],'message':getcomics.pause_message() if getcomics.pause_until()>time.time() else result.get('message') or 'Issue is unavailable.'},200
        direct=result.get('direct')
        if not direct or not getcomics.safe_dl(direct):raise ValueError('No verified direct file link.')
        num=comicvine.number(item['number'])
        if not num:raise ValueError('Invalid issue number')
        title=re.sub(r'[/\\\x00-\x1f]', '_', item['title']).strip(' .-')[:120]
        name=f"{title} Issue {num.zfill(3)} ({item['year']}).cbz"
        if not title or len(name.encode('utf8'))>220:raise ValueError('Invalid release filename.')
        target=selected_release_target(item)
        with db() as c:
            rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(target['publisher'],target['series']))]
        if any((i:=comicvine.identity(r,{})) and i[3]==num for r in rows):raise ValueError('Issue already in library.')
        job=downloads.enqueue(direct,name,auto_format=True,target=target,origin='manual')
        job['message']='Issue queued. Will file into its series.'
        return job,201

def follow_existing_series(pub,series):
    if not pub or not series:raise ValueError('Select a series')
    if new_series.tracked_entry(pub,series):return {'followed':new_series.set_followed(pub,series,True)}
    with db() as c:r=c.execute('SELECT file_count,start_year FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
    if not r or not r['file_count']:raise ValueError('Series not in the library')
    if r['start_year'] is None:raise ValueError('Series start year is not verified')
    try:v=comicvine.exact_volume(series,pub)
    except (comicvine.Temporary,OSError,ValueError,sqlite3.Error):raise ValueError('Comic Vine temporarily unavailable; try again later')
    if not v:raise ValueError('No unique Comic Vine match for this publisher, series and year')
    if any(x['id']==v['id'] for x in new_series.tracked()):raise ValueError('This Comic Vine volume is already followed under another folder')
    value={'id':v['id'],'title':v['name'],'publisher':pub,'start_year':int(v['start_year']),'release':'','cover':'','count':int(v.get('count_of_issues') or 0),'volume':v}
    # Following an existing library series is always future-only.
    new_series.add(v['id'],pub,series,value,backfill=False)
    return {'followed':True}
def follow_recent_gaps(item):
    pub,series=item['publisher'],item['series'];v=item['value']['volume']
    if item['value'].get('gcd_id'):
        try:issues=gcd_provider.recent_by_gcd_id(item['value']['gcd_id'],item['followed_on'])
        except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):return {'state':'temporary'}
    else:
        try:issues=comicvine.recent_follow_issues(v,item['followed_on'])
        except (comicvine.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):
            try:issues=gcd_provider.recent(v,item['followed_on'])
            except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):return {'state':'temporary'}
    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
    have=set();unknown=[]
    for row in rows:
        ident=comicvine.identity(row,{})
        if ident:have.add(ident[3])
        else:unknown.append(row)
    missing=[];seen=set();today=time.strftime('%Y-%m-%d')
    for i in issues:
        num=gcd_local.issue_numbers(i.get('issue_number'))[0] if i.get('source')=='GCD' else comicvine.number(i.get('issue_number'));date=str(i.get('store_date') or i.get('cover_date') or '')
        if not num or num in seen or not item['followed_on']<date<=today or not re.fullmatch(r'(?:18|19|20)\d{2}-\d{2}-\d{2}',date):continue
        seen.add(num)
        if num in have:continue
        # Unnumbered extras from older years do not block a long ongoing run.
        # If a local ambiguous filename contains this issue number, hold it.
        if any(num in {comicvine.number(x) for x in re.findall(r'(?<![A-Za-z0-9])\d+(?:\.\d+)?(?![A-Za-z0-9])',u['title'])} for u in unknown):continue
        missing.append({'number':num,'title':i.get('name') or '','date':i.get('cover_date'),'store_date':i.get('store_date'),'source_url':None if i.get('source')=='GCD' else comicvine.source_url(i.get('site_detail_url'),i['id'])})
    return {'state':'matched','volume':v['name'] if v else item['value']['title'],'year':v['start_year'] if v else item['value']['start_year'],'missing':missing}
def source_only_gaps(pub,series,rows):
    registrations=source_releases.registrations()
    pages={p for p,folder in registrations.items() if tuple(folder)==(pub,series)}
    if not pages:return None
    raw=source_releases.read();feed=source_feed({'updated':raw['updated'],'items':raw['items'],'extras':[]})['items'];known_pages={i['page'] for i in feed}
    for page in pages-known_pages:
        item=discover_entry(page)
        if item:feed.append(item)
    anchors=[i for i in feed if i['page'] in pages]
    known={}
    for i in feed:
        selected=i['page'] in pages
        same_run=any(a['publisher'] and i['publisher'] and comicvine.publisher(a['publisher'])==comicvine.publisher(i['publisher']) and comicvine.norm(a['title'])==comicvine.norm(i['title']) and a['year']==i['year'] for a in anchors)
        if not selected and not same_run:continue
        n=comicvine.number(i['number'])
        if n:known[n]={'number':n,'title':'','date':i.get('listing_date') or (time.strftime('%Y-%m-%d',time.gmtime(i['listed'])) if i['listed'] else None),'store_date':i.get('listing_date') or (time.strftime('%Y-%m-%d',time.gmtime(i['listed'])) if i['listed'] else None),'release_year':i['year'],'source_page':i['page']}
    for page,record in source_releases.source_bundle_records().items():
        run=record['run']
        for n,route in (run.get('issue_targets') or {}).items():
            if (route['publisher'],route['series'])==(pub,series):known.setdefault(n,{'number':n,'title':'','date':None,'store_date':None,'source_page':page})
    owned={v[3] for row in rows if (v:=comicvine.identity(row,{}))}
    missing=[v for n,v in known.items() if n not in owned]
    missing.sort(key=lambda x:float(x['number']))
    volume=comicvine.clean_series(series)[0]
    return {'state':'matched','provider':'GetComics release listings','volume':volume,'year':None,'catalog_total':len(set(known)|owned),'owned':len(owned),'owned_numbers':sorted(owned,key=float),'unknown_local':max(0,len(rows)-len(owned)),'unknown_catalog':1,'missing':missing,'number_aliases':{},'expires':int(time.time())+3600}

def publisher_catalog_gaps(pub,series,rows):
    try:records=json.loads((DATA/'publisher-series-catalog.json').read_text())
    except (OSError,ValueError):return None
    matches=[r for r in records if comicvine.publisher(r.get('publisher'))==comicvine.publisher(pub) and comicvine.norm(r.get('title'))==comicvine.norm(comicvine.clean_series(series)[0]) and comicvine.clean_series(series)[1] in (None,r.get('start_year'))]
    if len(matches)!=1:return None
    r=matches[0];numbers={}
    if r.get('checked_through') and r['checked_through']<time.strftime('%Y-%m-%d',time.gmtime()):return None
    for item in r.get('issues',[]):
        n=comicvine.number(item.get('number'));date=str(item.get('date') or '');url=str(item.get('source_url') or '')
        if not n or not re.fullmatch(r'(?:18|19|20)\d{2}-\d{2}-\d{2}',date) or not url.startswith(('https://prhcomics.com/book/?isbn=','https://dynamite.com/','https://imagecomics.com/comics/releases/')):return None
        if date>time.strftime('%Y-%m-%d',time.gmtime()):continue
        numbers[n]={'number':n,'title':'','date':date,'store_date':date,'source_url':url}
    if not numbers:return None
    owned={v[3] for row in rows if (v:=comicvine.identity(row,{}))}
    missing=[x for n,x in numbers.items() if n not in owned];missing.sort(key=lambda i:float(i['number']))
    return {'state':'matched','provider':'Publisher catalog','volume':r['title'],'year':r['start_year'],'catalog_total':len(numbers),'owned':len(owned&set(numbers)),'owned_numbers':sorted(owned&set(numbers),key=float),'unknown_local':max(0,len(rows)-len(owned)),'unknown_catalog':0,'missing':missing,'number_aliases':{},'expires':int(time.time())+86400}

def verified_run_total(pub,series,start_year):
    try:records=json.loads((DATA/'publisher-series-catalog.json').read_text())
    except (OSError,ValueError):return None
    title=comicvine.norm(comicvine.clean_series(series)[0]);matches=[r for r in records if comicvine.publisher(r.get('publisher'))==comicvine.publisher(pub) and comicvine.norm(r.get('title'))==title and str(r.get('start_year'))==str(start_year) and isinstance(r.get('complete_issue_count'),int) and 0<r['complete_issue_count']<=10000 and str(r.get('source','')).startswith(('https://lunardistribution.com/','https://www.lunardistribution.com/','https://ignitionpress.com/','https://prhcomics.com/'))]
    return matches[0]['complete_issue_count'] if len(matches)==1 else None

def merge_registered_issue_gaps(pub,series,rows,result):
    if result.get('state')!='matched' or result.get('provider') not in (None,'Comic Vine',gcd_local.SOURCE):return result
    existing={str(n) for n in result.get('owned_numbers',[])}|{str(i['number']) for i in result.get('missing',[])}
    owned={v[3] for row in rows if (v:=comicvine.identity(row,{}))}
    extra_missing=[];extra_owned=[];extra=set()
    for page,folder in source_releases.registrations().items():
        if tuple(folder)!=(pub,series):continue
        item=source_releases.lookup_item(page)
        if not item or int(item['year'])<int(result.get('year') or 0):continue
        if comicvine.title_key(comicvine.clean_series(series)[0])!=comicvine.title_key(comicvine.clean_series(item['title'])[0]):
            # Only a uniquely verified GCD continuation may bridge spellings.
            alias=gcd_local.release_count({**item,'publisher':pub})
            if not alias or str(alias['start_year'])!=str(result.get('year')) or comicvine.title_key(alias['title'])!=comicvine.title_key(comicvine.clean_series(series)[0]):continue
        n=comicvine.number(item['number'])
        if not n or n in existing or n in extra:continue
        extra.add(n)
        if n in owned:extra_owned.append(n)
        else:
            date=item.get('listing_date') or (time.strftime('%Y-%m-%d',time.gmtime(item['listed'])) if item.get('listed') else None)
            extra_missing.append({'number':n,'title':'','date':date,'store_date':date,'release_year':item['year'],'source_page':page})
    if not extra:return result
    missing=sorted(result.get('missing',[])+extra_missing,key=lambda i:float(i['number']))
    total=verified_run_total(pub,series,result.get('year'))
    resolved_local=sum(1 for row in rows if (v:=comicvine.identity(row,{})) and v[3] in extra_owned) if result.get('provider')==gcd_local.SOURCE else 0
    unknown_local=max(0,result.get('unknown_local',0)-resolved_local)
    exact_complete=total is not None and (existing|extra)=={str(n) for n in range(1,total+1)} and not unknown_local
    provider=result.get('provider') or 'Comic Vine'
    return {**result,'unknown_local':unknown_local,'provider':provider+(' + verified publisher run' if exact_complete else ' + registered release listings'),'canonical_count':result['catalog_total'],'catalog_total':result['catalog_total']+len(extra),'owned':result['owned']+len(extra_owned),'owned_numbers':sorted(set(result.get('owned_numbers',[]))|set(extra_owned),key=float),'unknown_catalog':0 if exact_complete else max(1,result.get('unknown_catalog',0)),'missing':missing}

def series_gap_result(pub,series,rows,cached_only=False,prefer_live=False):
    tracked=new_series.tracking(pub,series)
    source_result=source_only_gaps(pub,series,rows) if not tracked else None
    verified=publisher_catalog_gaps(pub,series,rows)
    source_volume=None
    if source_result or (tracked and tracked.get('gcd_id')):
        registered=source_releases.registrations();metadata=source_releases.metadata()
        anchors=[source_releases.lookup_item(page) for page,folder in registered.items() if tuple(folder)==(pub,series)]
        anchors=[i for i in anchors if i and i.get('number')]
        anchors.sort(key=lambda i:float(comicvine.number(i['number']) or 0),reverse=True)
        for anchor in anchors[:1]:
            value=(metadata.get(anchor['page']) or {}).get('value')
            if value and value.get('volume') and comicvine.publisher(value['publisher'])==comicvine.publisher(pub) and (not tracked or str(tracked.get('start_year'))==str(value.get('start_year'))):source_volume=value['volume']
            elif not cached_only:
                try:
                    value=resolve_release_volume({**anchor,'publisher':pub,**({'gcd_metadata':{'publisher':pub,'start_year':tracked['start_year']}} if tracked and tracked.get('gcd_id') else {})});source_releases.save_metadata(anchor['page'],'matched',value);source_volume=value['volume']
                except (ValueError,comicvine.Temporary,OSError,sqlite3.Error,KeyError,TypeError):pass
    if not rows and not tracked and not source_volume:return verified or source_result or {'state':'unmatched','message':'Series not found'}
    canonical=canonical_volume(pub,series,tracked) or source_volume
    volume=(tracked.get('volume') if tracked else None) or source_volume or canonical
    if tracked and tracked.get('gcd_id') and not volume and not cached_only and prefer_live:
        try:volume=comicvine.exact_volume(tracked['title']+' ('+str(tracked['start_year'])+')',pub)
        except (comicvine.Temporary,OSError,ValueError,sqlite3.Error):pass
    result=comicvine.series_gaps(rows,cached_only=True,volume=volume)
    if result.get('state')=='matched':
        result=merge_registered_issue_gaps(pub,series,rows,result)
        if verified and verified['catalog_total']>=result['catalog_total'] and (result.get('unknown_catalog') or result.get('unknown_local')):result=verified
        if rows and not cached_only:save_coverage(pub,series,result,rows)
        return result
    alternate=None
    if tracked and tracked.get('gcd_id'):
        alternate=gcd_local.registered_gaps(tracked,rows,gcd_provider.get_cache('gcd-series-recent:'+str(tracked['gcd_id'])))
    if alternate is None and canonical:
        try:
            live_gcd=gcd_provider.gaps(canonical,rows,cached_only=True)
            if live_gcd and live_gcd.get('state')=='matched':alternate=live_gcd
        except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if alternate is None:
        try:alternate=gcd_local.gaps(pub,series,rows,canonical)
        except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if alternate is None and source_result:
        for anchor in anchors[:1]:
            try:
                match=gcd_local.release_count({**anchor,'publisher':pub})
                if match:
                    alternate=gcd_local.registered_gaps({**match,'release_issue':{k:anchor[k] for k in ('number','year','listed','page')}},rows)
            except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if alternate is not None and (not prefer_live or cached_only):
        alternate=merge_registered_issue_gaps(pub,series,rows,alternate)
        if verified and verified['catalog_total']>=alternate['catalog_total']:alternate=verified
        if rows and not cached_only:save_coverage(pub,series,alternate,rows)
        return alternate
    if not cached_only:
        result=comicvine.series_gaps(rows,volume=volume)
        if result.get('state')!='matched' and canonical:
            try:
                live_gcd=gcd_provider.gaps(canonical,rows)
                if live_gcd is not None and (live_gcd.get('state')=='matched' or alternate is None):result=live_gcd
            except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    elif canonical and alternate is None:
        try:
            x=gcd_provider.gaps(canonical,rows,cached_only=True)
            if x is not None:result=x
        except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if result.get('state')!='matched' and alternate is not None:result=alternate
    if verified is not None and (result.get('state')!='matched' or (verified['catalog_total']>=result['catalog_total'] and (result.get('unknown_catalog') or result.get('unknown_local')))):result=verified
    if result.get('state')!='matched' and source_result is not None:result=source_result
    result=merge_registered_issue_gaps(pub,series,rows,result)
    if rows and not cached_only:save_coverage(pub,series,result,rows)
    return result
def init_coverage():
    with sqlite3.connect(COVERAGE_DB,timeout=10) as c:
        c.execute('CREATE TABLE IF NOT EXISTS coverage(publisher TEXT NOT NULL, series TEXT NOT NULL, signature TEXT NOT NULL, state TEXT NOT NULL, missing INTEGER NOT NULL, owned INTEGER NOT NULL, catalog INTEGER NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(publisher,series))')
        c.execute('CREATE TABLE IF NOT EXISTS attempts(publisher TEXT NOT NULL,series TEXT NOT NULL,signature TEXT NOT NULL,state TEXT NOT NULL,checked_at INTEGER NOT NULL,retry_after INTEGER NOT NULL,PRIMARY KEY(publisher,series))')
        c.execute('CREATE TABLE IF NOT EXISTS page_lookup_retry(publisher TEXT NOT NULL,series TEXT NOT NULL,retry_after INTEGER NOT NULL,PRIMARY KEY(publisher,series))')
        c.execute('CREATE TABLE IF NOT EXISTS page_lookup_queue(publisher TEXT NOT NULL,series TEXT NOT NULL,requested INTEGER NOT NULL,next_at INTEGER NOT NULL,priority INTEGER NOT NULL,PRIMARY KEY(publisher,series))')
        c.execute('CREATE TABLE IF NOT EXISTS offline_scan(publisher TEXT NOT NULL,series TEXT NOT NULL,signature TEXT NOT NULL,snapshot TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(publisher,series))')
        c.execute('CREATE TABLE IF NOT EXISTS coverage_source(publisher TEXT NOT NULL,series TEXT NOT NULL,signature TEXT NOT NULL,provider TEXT NOT NULL,PRIMARY KEY(publisher,series))')
        library_scan_schema(c)
        # Preserve previously verified series across upgrade.
        c.execute("INSERT OR IGNORE INTO attempts SELECT publisher,series,signature,CASE WHEN state IN ('complete','missing') THEN 'verified' ELSE 'partial' END,max(0,expires-86400),expires FROM coverage")
    os.chmod(COVERAGE_DB,0o600)
def save_coverage(pub,series,result,rows=None):
    if rows is None or result.get('state')=='unchecked':return
    h=hashlib.sha256()
    for ident in sorted(r['id'] for r in rows):h.update(ident.encode())
    signature=h.hexdigest();now=int(time.time());state=result.get('state','temporary')
    with sqlite3.connect(COVERAGE_DB,timeout=10) as c:
        if state=='matched':
            source=result.get('provider') or 'Comic Vine'
            if source==gcd_local.SOURCE:
                old=c.execute("SELECT v.state,cs.provider FROM coverage v LEFT JOIN coverage_source cs USING(publisher,series,signature) WHERE v.publisher=? AND v.series=? AND v.signature=? AND v.expires>?",(pub,series,signature,now)).fetchone()
                if old and old[0] in ('complete','missing') and old[1]!=gcd_local.SOURCE:return
            tag='missing' if result['missing'] else 'complete'
            if result.get('unknown_local') or not result.get('catalog_total') or (result.get('unknown_catalog') and not result.get('missing')):tag='unchecked'
            checked_at=min(now,max(0,result.get('expires',now+86400)-86400))
            # Older volumes change rarely; current runs are rechecked more often.
            year=max([r.get('year') or 0 for r in rows],default=0)
            ttl=7*86400 if year>=time.gmtime().tm_year-2 else 90*86400
            expires=max(now+60,checked_at+ttl)
            c.execute('INSERT OR REPLACE INTO coverage VALUES (?,?,?,?,?,?,?,?)',(pub,series,signature,tag,len(result['missing']),result['owned'],result['catalog_total'],expires))
            c.execute('INSERT OR REPLACE INTO coverage_source VALUES (?,?,?,?)',(pub,series,signature,source))
            retry=now+300 if source==gcd_local.SOURCE and tag=='unchecked' else expires
            c.execute('INSERT OR REPLACE INTO attempts VALUES (?,?,?,?,?,?)',(pub,series,signature,'verified' if tag!='unchecked' else 'partial',checked_at,retry))
        elif state in ('unmatched','too_large'):
            c.execute('INSERT OR REPLACE INTO attempts VALUES (?,?,?,?,?,?)',(pub,series,signature,state,now,now+30*86400))
        elif state=='temporary':
            old=c.execute('SELECT state FROM attempts WHERE publisher=? AND series=? AND signature=?',(pub,series,signature)).fetchone()
            if old and old[0] not in ('retry',):
                c.execute('UPDATE attempts SET retry_after=? WHERE publisher=? AND series=?',(now+1800,pub,series))
            else:c.execute('INSERT OR REPLACE INTO attempts VALUES (?,?,?,?,?,?)',(pub,series,signature,'retry',now,now+1800))
def persist_visible_coverage(pub,series,result,rows):
    if not rows or result.get('state')!='matched':return
    signature=hashlib.sha256(''.join(sorted(r['id'] for r in rows)).encode()).hexdigest()
    tag='missing' if result.get('missing') else 'complete'
    if result.get('unknown_local') or not result.get('catalog_total') or (result.get('unknown_catalog') and not result.get('missing')):tag='unchecked'
    expected=(tag,len(result.get('missing',[])),result.get('owned',0),result.get('catalog_total',0),result.get('provider') or 'Comic Vine')
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        row=c.execute('SELECT v.state,v.missing,v.owned,v.catalog,cs.provider FROM coverage v LEFT JOIN coverage_source cs USING(publisher,series,signature) WHERE v.publisher=? AND v.series=? AND v.signature=? AND v.expires>?',(pub,series,signature,int(time.time()))).fetchone()
    if row!=expected:save_coverage(pub,series,result,rows)

LIBRARY_SCAN_LOCK=threading.Lock()
LIBRARY_SCAN_WAKE=threading.Event()
LIBRARY_SCAN_LIVE={'state':'starting','current':None,'next_at':None}
def library_scan_schema(c):
    c.execute("CREATE TABLE IF NOT EXISTS library_scan_run (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL, started INTEGER NOT NULL, finished INTEGER, state TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS library_scan_items (publisher TEXT NOT NULL, series TEXT NOT NULL, signature TEXT NOT NULL, state TEXT NOT NULL, retry_at INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(publisher,series))")
    if 'files' not in {r[1] for r in c.execute('PRAGMA table_info(library_scan_items)')}:c.execute('ALTER TABLE library_scan_items ADD COLUMN files INTEGER NOT NULL DEFAULT 0')
    columns={r[1] for r in c.execute('PRAGMA table_info(library_scan_items)')}
    if 'volume_json' not in columns:c.execute('ALTER TABLE library_scan_items ADD COLUMN volume_json TEXT')
    if 'identity_checked' not in columns:c.execute('ALTER TABLE library_scan_items ADD COLUMN identity_checked INTEGER NOT NULL DEFAULT 0')
    if 'batch_failed' not in columns:c.execute('ALTER TABLE library_scan_items ADD COLUMN batch_failed INTEGER NOT NULL DEFAULT 0')
    c.execute("CREATE TABLE IF NOT EXISTS library_scan_batch (id INTEGER PRIMARY KEY CHECK(id=1), volumes TEXT NOT NULL, items TEXT NOT NULL, total INTEGER, attempts INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0)")
    c.execute("CREATE INDEX IF NOT EXISTS library_scan_pending ON library_scan_items(state,retry_at,publisher,series)")
    c.execute("CREATE TABLE IF NOT EXISTS library_scan_recent (id INTEGER PRIMARY KEY AUTOINCREMENT, publisher TEXT NOT NULL, series TEXT NOT NULL, title TEXT NOT NULL, number TEXT, state TEXT NOT NULL, checked_at INTEGER NOT NULL)")

def library_scan_status():
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        c.row_factory=sqlite3.Row;library_scan_schema(c)
        run=c.execute('SELECT * FROM library_scan_run WHERE id=1').fetchone()
        counts=dict(c.execute('SELECT state,count(*) FROM library_scan_items GROUP BY state').fetchall()) if run else {}
        file_counts=c.execute("SELECT coalesce(sum(files),0),coalesce(sum(CASE WHEN state NOT IN ('local','online','catalog') THEN files ELSE 0 END),0) FROM library_scan_items").fetchone() if run else (0,0)
        recent=[dict(r) for r in c.execute('SELECT publisher,series,title,number,state,checked_at FROM library_scan_recent ORDER BY id DESC LIMIT 12')] if run else []
        identity_prepared=c.execute("SELECT count(*) FROM library_scan_items WHERE identity_checked=1 OR state NOT IN ('local','online','catalog')").fetchone()[0] if run else 0
    total=sum(counts.values());remaining=counts.get('local',0)+counts.get('online',0)+counts.get('catalog',0)
    data={'state':'idle','mode':None,'started':None,'finished':None,'total':0,'reviewed':0,'matched':0,'partial':0,'unmatched':0,'deferred':0,'skipped':0,'remaining':0,'local_remaining':0,'current':None,'next_at':None}
    data.update(files_total=file_counts[0],files_reviewed=file_counts[1],recent=recent,identity_prepared=identity_prepared,batch_ready=counts.get('catalog',0))
    data['comicvine_configured']=comicvine.KEY.is_file()
    data['default_mode']='comicvine' if os.environ.get('COMICS_CV_SCAN_ONLY')=='1' and not gcd_local.ready() else 'auto'
    if run:
        data.update(mode=run['mode'],started=run['started'],finished=run['finished'],state=run['state'],total=total,reviewed=total-remaining,remaining=remaining,local_remaining=counts.get('local',0),matched=counts.get('matched',0),partial=counts.get('partial',0),unmatched=counts.get('unmatched',0),deferred=counts.get('deferred',0),skipped=counts.get('skipped',0))
        if run['state']=='running':data.update(LIBRARY_SCAN_LIVE)
    return data

def start_library_scan(mode='auto'):
    if mode not in ('auto','comicvine'):raise ValueError('Choose a metadata provider.')
    if os.environ.get('COMICS_CV_SCAN_ONLY')=='1' and mode!='comicvine' and not gcd_local.ready():raise ValueError('Install the local metadata snapshot or choose ComicVine.')
    if mode=='comicvine' and not comicvine.KEY.is_file():raise ValueError('Configure a Comic Vine key in Settings first.')
    if not DB.exists():raise ValueError('Wait for the file index to finish.')
    with LIBRARY_SCAN_LOCK:
        with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
            library_scan_schema(c);run=c.execute("SELECT state FROM library_scan_run WHERE id=1").fetchone()
            if not run or run[0]!='running':
                with db() as index:
                    rows=index.execute("SELECT s.publisher,s.series,s.signature,s.file_count FROM series_stats s WHERE "+SCAN_WHERE+" ORDER BY s.publisher,s.series").fetchall()
                now=int(time.time())
                c.execute('DELETE FROM library_scan_items')
                c.execute('DELETE FROM library_scan_recent')
                c.execute('DELETE FROM library_scan_batch')
                c.executemany("INSERT INTO library_scan_items(publisher,series,signature,files,state) VALUES (?,?,?,?,'local')",rows)
                c.execute("INSERT OR REPLACE INTO library_scan_run VALUES (1,?,?,?,?)",(mode,now,now if not rows else None,'running' if rows else 'complete'))
                LIBRARY_SCAN_LIVE.update(state='checking_local',current=None,next_at=None)
        LIBRARY_SCAN_WAKE.set()
    return library_scan_status()

def stop_library_scan():
    with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
        library_scan_schema(c)
        c.execute("UPDATE library_scan_run SET state='stopped',finished=? WHERE id=1 AND state='running'",(int(time.time()),))
    LIBRARY_SCAN_WAKE.set()
    return library_scan_status()

def library_scan_running():
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        library_scan_schema(c)
        return bool(c.execute("SELECT 1 FROM library_scan_run WHERE state='running'").fetchone())

def scan_library_rows(item):
    with db() as c:
        rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(item['publisher'],item['series']))]
    return rows

def mark_library_scan(item,state,retry=0,attempt=False,rows=None,result=None):
    with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
        c.execute('UPDATE library_scan_items SET state=?,retry_at=?,attempts=attempts+? WHERE publisher=? AND series=?',(state,retry,int(attempt),item['publisher'],item['series']))
        if rows is not None and state not in ('local','online','catalog'):
            # The provider returns issue pages; report actual local file matches.
            c.execute('UPDATE library_scan_items SET files=? WHERE publisher=? AND series=?',(len(rows),item['publisher'],item['series']))
            owned=set((result or {}).get('owned_numbers') or [])
            events=[];now=int(time.time())
            for row in rows:
                ident=comicvine.identity(row,{})
                number=ident[3] if ident else None
                outcome='matched' if number and number in owned else 'review' if state in ('matched','partial') else state
                events.append((item['publisher'],item['series'],str(row.get('title') or '')[:400],number,outcome,now))
            c.executemany('INSERT INTO library_scan_recent(publisher,series,title,number,state,checked_at) VALUES (?,?,?,?,?,?)',events[-100:])
            c.execute('DELETE FROM library_scan_recent WHERE id NOT IN (SELECT id FROM library_scan_recent ORDER BY id DESC LIMIT 100)')

def library_scan_result(item,rows,mode,cached_only):
    pub,series=item['publisher'],item['series']
    if mode=='comicvine':
        v=canonical_volume(pub,series,new_series.tracking(pub,series))
        return comicvine.series_gaps(rows,cached_only=cached_only,volume=v)
    return series_gap_result(pub,series,rows,cached_only=cached_only,prefer_live=not cached_only)

def library_scan_terminal(item,rows,result):
    state=result.get('state')
    if state=='matched':
        if rows:save_coverage(item['publisher'],item['series'],result,rows)
        mark_library_scan(item,'partial' if result.get('unknown_catalog') or result.get('unknown_local') or not result.get('catalog_total') else 'matched',rows=rows,result=result)
        return True
    return False

def library_scan_set_identity(item,v):
    with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
        if v:
            c.execute("UPDATE library_scan_items SET state='catalog',volume_json=?,identity_checked=1,retry_at=0 WHERE publisher=? AND series=?",(json.dumps(v,ensure_ascii=False),item['publisher'],item['series']))
        else:
            c.execute("UPDATE library_scan_items SET identity_checked=1 WHERE publisher=? AND series=?",(item['publisher'],item['series']))

def library_scan_resolve(item,rows):
    pub,series=item['publisher'],item['series']
    v=canonical_volume(pub,series,new_series.tracking(pub,series))
    if v:return v
    title,year=comicvine.clean_series(series)
    if not title:return None
    if not comicvine.LOCK.acquire(timeout=2):raise comicvine.Temporary('Comic Vine busy')
    try:
        results=comicvine.volume_search(title,pub)
        candidates=[v for v in results if comicvine.publisher(v['publisher'].get('name'))==comicvine.publisher(pub) and (not year or str(v.get('start_year'))==str(year))]
        if len(candidates)==1:v=candidates[0]
        elif candidates:v=comicvine.resolve_owned_volume(rows,candidates)
        else:v=None
        if v:comicvine.remember_bound_volume(pub,series,v)
        return v
    finally:comicvine.LOCK.release()

def library_scan_remember_batch_failure(volumes):
    ids={v['id'] for v in volumes}
    with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
        for pub,series,raw in c.execute("SELECT publisher,series,volume_json FROM library_scan_items WHERE state='catalog'").fetchall():
            if raw and json.loads(raw)['id'] in ids:c.execute("UPDATE library_scan_items SET batch_failed=1 WHERE publisher=? AND series=?",(pub,series))
        c.execute('DELETE FROM library_scan_batch')

def library_scan_batch_page(batch):
    volumes=json.loads(batch['volumes']);items=json.loads(batch['items']);ids={v['id']:v for v in volumes};offset=len(items)
    now=int(time.time())
    if batch['retry_at']>now:
        # Other catalog or unidentified series can still progress while this
        # group is waiting for a transient retry.
        return False
    if not cv_available(comicvine.HOUR_LIMIT):
        LIBRARY_SCAN_LIVE.update(state='waiting_quota',current=None,next_at=cv_retry_at(comicvine.HOUR_LIMIT));return False
    LIBRARY_SCAN_LIVE.update(state='checking_provider',current=f'Fetching issue metadata · {offset} received for {len(ids)} series',next_at=None)
    try:
        if not comicvine.LOCK.acquire(timeout=2):raise comicvine.Temporary('Comic Vine busy')
        try:
            r=comicvine.request('issues',{'filter':'volume:'+'|'.join(map(str,ids)),'field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100,'offset':offset,'sort':'id:asc'})
        finally:comicvine.LOCK.release()
        page=r.get('results');total=r.get('number_of_total_results')
        if type(total) is not int or total<offset or total>10000 or (batch['total'] is not None and total!=batch['total']) or not isinstance(page,list) or len(page)>100 or (not page and offset<total):raise ValueError('Incomplete provider page')
        seen={i['id'] for i in items}
        for i in page:
            if not isinstance(i,dict) or type(i.get('id')) is not int or i['id'] in seen or not isinstance(i.get('volume'),dict) or i['volume'].get('id') not in ids:raise ValueError('Unexpected provider identity')
            seen.add(i['id'])
        combined=items+page
        if len(combined)>total:raise ValueError('Provider result changed')
        if len(combined)<total:
            with sqlite3.connect(COVERAGE_DB,timeout=5) as c:c.execute('UPDATE library_scan_batch SET items=?,total=?,attempts=0,retry_at=0 WHERE id=1',(json.dumps(combined),total))
            return True
        groups={vid:[] for vid in ids}
        for i in combined:groups[i['volume']['id']].append(i)
        complete=set()
        for vid,group in groups.items():
            if len(group)!=ids[vid].get('count_of_issues') or not group:continue
            comicvine.cache_put('series-issues',str(vid),group,comicvine.historical_catalog_ttl(ids[vid],group));complete.add(vid)
        comicvine.record_metadata_batch('issues',len(complete),sum(len(groups[vid]) for vid in complete))
        library_scan_remember_batch_failure([v for v in volumes if v['id'] not in complete])
        return True
    except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        if not cv_available(comicvine.HOUR_LIMIT):
            LIBRARY_SCAN_LIVE.update(state='waiting_quota',current=None,next_at=cv_retry_at(comicvine.HOUR_LIMIT));return False
        if batch['attempts']>=1:library_scan_remember_batch_failure(volumes)
        else:
            with sqlite3.connect(COVERAGE_DB,timeout=5) as c:c.execute('UPDATE library_scan_batch SET attempts=attempts+1,retry_at=? WHERE id=1',(now+300,))
        return True

def library_scan_cached(item,rows,mode):
    try:
        if item.get('volume_json'):
            return comicvine.series_gaps(rows,cached_only=True,volume=json.loads(item['volume_json']))
        return library_scan_result(item,rows,mode,True)
    except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):return {'state':'temporary'}

def library_scan_complete_cached(item,rows,result,mode):
    incomplete_gcd=mode=='auto' and result.get('state')=='matched' and result.get('provider') in (gcd_local.SOURCE,'Grand Comics Database') and (result.get('unknown_catalog') or result.get('unknown_local')) and comicvine.KEY.is_file()
    return not incomplete_gcd and library_scan_terminal(item,rows,result)

def library_scan_step():
    # Explicit user scan still honors the same total budget, rather than
    # incorrectly restricting it to the historical background allowance.
    with comicvine.explicit_scan_requests(),LIBRARY_SCAN_LOCK:
        with sqlite3.connect(COVERAGE_DB,timeout=5) as c:
            c.row_factory=sqlite3.Row;library_scan_schema(c)
            run=c.execute("SELECT mode FROM library_scan_run WHERE state='running'").fetchone()
            if not run:return False
            mode=run['mode'];now=int(time.time())
            ready_count=c.execute("SELECT count(*) FROM library_scan_items WHERE state='catalog' AND retry_at<=?",(now,)).fetchone()[0]
            batch_due=c.execute("SELECT 1 FROM library_scan_batch WHERE id=1 AND retry_at<=?",(now,)).fetchone()
            provider_first=bool((ready_count>=50 or batch_due) and cv_available(comicvine.HOUR_LIMIT))
            local=[] if provider_first else [dict(r) for r in c.execute("SELECT * FROM library_scan_items WHERE state='local' ORDER BY publisher,series LIMIT 20")]
            promote=[dict(r) for r in c.execute("SELECT * FROM library_scan_items WHERE state='online' AND identity_checked=0 ORDER BY publisher,series LIMIT 20")] if not local and not provider_first else []
        # Prepare short chunks when needed, but do not starve ready provider batches.
        if local or promote:
            for item in local or promote:
                if not library_scan_running():return False
                LIBRARY_SCAN_LIVE.update(state='checking_local',current=item['series'],next_at=None)
                rows=scan_library_rows(item)
                if not rows:mark_library_scan(item,'skipped');continue
                if len(rows)>10000:mark_library_scan(item,'partial');continue
                result=library_scan_cached(item,rows,mode)
                if library_scan_complete_cached(item,rows,result,mode):continue
                if not comicvine.KEY.is_file():
                    mark_library_scan(item,'unmatched' if result.get('state')=='unmatched' else 'deferred',rows=rows);continue
                v=canonical_volume(item['publisher'],item['series'],new_series.tracking(item['publisher'],item['series']))
                if v:library_scan_set_identity(item,v)
                else:
                    mark_library_scan(item,'online')
                    library_scan_set_identity(item,None)
            return True
        with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
            c.row_factory=sqlite3.Row
            batch=c.execute("SELECT * FROM library_scan_batch WHERE id=1").fetchone()
            ready=[dict(r) for r in c.execute("SELECT * FROM library_scan_items WHERE state='catalog' AND retry_at<=? ORDER BY batch_failed,publisher,series LIMIT 100",(now,))]
            unknown=[dict(r) for r in c.execute("SELECT * FROM library_scan_items WHERE state='online' AND retry_at<=? ORDER BY publisher,series LIMIT 12",(now,))]
            future=c.execute("SELECT min(retry_at) FROM library_scan_items WHERE state IN ('online','catalog')").fetchone()[0]
        # Apply every already-complete issue cache in one pass, even while
        # the upstream API is paused.
        matched_any=False;needs=[]
        for item in ready:
            rows=scan_library_rows(item)
            if not rows:mark_library_scan(item,'skipped');matched_any=True;continue
            result=library_scan_cached(item,rows,mode)
            if library_scan_complete_cached(item,rows,result,mode):matched_any=True;continue
            needs.append(item)
        if matched_any:return True
        if not ready and not unknown and future is None and not provider_first:
            with sqlite3.connect(COVERAGE_DB,timeout=5) as c:c.execute("UPDATE library_scan_run SET state='complete',finished=? WHERE id=1 AND state='running'",(now,))
            LIBRARY_SCAN_LIVE.update(state='complete',current=None,next_at=None);return False
        if not library_scan_running():return False
        if not cv_available(comicvine.HOUR_LIMIT):
            LIBRARY_SCAN_LIVE.update(state='waiting_quota' if comicvine.KEY.is_file() else 'waiting_key',current=None,next_at=cv_retry_at(comicvine.HOUR_LIMIT) if comicvine.KEY.is_file() else None);return False
        if batch and batch['retry_at']<=now:return library_scan_batch_page(batch)
        active_ids={v['id'] for v in json.loads(batch['volumes'])} if batch else set()
        # Resolve unknown titles separately, then use the verified IDs in
        # grouped issue queries. No title lookup for already-known volumes.
        if unknown and (not needs or len(needs)<12 or batch):
            for item in unknown:
                if not library_scan_running():return False
                if not cv_available(comicvine.HOUR_LIMIT):break
                LIBRARY_SCAN_LIVE.update(state='checking_provider',current='Identifying '+item['series'],next_at=None)
                rows=scan_library_rows(item)
                if not rows:mark_library_scan(item,'skipped');continue
                try:v=library_scan_resolve(item,rows)
                except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,TypeError,KeyError):
                    if not cv_available(comicvine.HOUR_LIMIT):break
                    mark_library_scan(item,'deferred' if item['attempts']>=1 else 'online',now+300,attempt=True,rows=rows);continue
                if v:library_scan_set_identity(item,v)
                else:
                    save_coverage(item['publisher'],item['series'],{'state':'unmatched'},rows)
                    mark_library_scan(item,'unmatched',rows=rows)
            return True
        # Refresh summaries for up to 100 IDs using the existing batch
        # client, then page up to 50 complete volume catalogs as one group.
        if not batch:
            chosen={v['id']:v for item in needs if not item['batch_failed'] and (v:=json.loads(item['volume_json'])) and type(v.get('id')) is int}
            if chosen:
                try:fresh=comicvine.refresh_known_volumes(list(chosen.values())[:100])
                except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,TypeError,KeyError):
                    if not cv_available(comicvine.HOUR_LIMIT):return False
                    fresh=[]
                fresh_ids={v['id'] for v in fresh if type(v.get('count_of_issues')) is int and 0<v['count_of_issues']<=10000}
                rejected=[v for vid,v in chosen.items() if vid not in fresh_ids]
                if rejected:library_scan_remember_batch_failure(rejected)
                group=[];total=0
                for v in fresh:
                    n=v.get('count_of_issues')
                    if type(n) is not int or not 0<n<=10000:continue
                    if group and (len(group)>=50 or total+n>1000):break
                    group.append(v);total+=n
                if group:
                    with sqlite3.connect(COVERAGE_DB,timeout=5) as c:c.execute('INSERT OR REPLACE INTO library_scan_batch VALUES (1,?,?,NULL,0,0)',(json.dumps(group),'[]'))
                    return True
                library_scan_remember_batch_failure(list(chosen.values()))
        # Individually retry only a volume whose grouped response failed.
        for item in needs:
            v=json.loads(item['volume_json'])
            if v['id'] in active_ids:continue
            if not item['batch_failed']:continue
            rows=scan_library_rows(item)
            LIBRARY_SCAN_LIVE.update(state='checking_provider',current=item['series'],next_at=None)
            try:r=comicvine.series_gaps(rows,volume=v)
            except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,TypeError,KeyError):r={'state':'temporary'}
            if library_scan_terminal(item,rows,r):return True
            if r.get('state') in ('unmatched','too_large'):
                mark_library_scan(item,'unmatched' if r['state']=='unmatched' else 'partial',rows=rows);return True
            if r.get('state')=='checking':
                mark_library_scan(item,'catalog',now+60);return True
            if not cv_available(comicvine.HOUR_LIMIT):return False
            mark_library_scan(item,'deferred' if item['attempts']>=1 else 'catalog',now+300,attempt=True,rows=rows);return True
        LIBRARY_SCAN_LIVE.update(state='waiting_retry',current=None,next_at=max(now+1,min([t for t in (future,batch['retry_at'] if batch else None) if t is not None],default=now+30)));return False

def manual_library_scan_loop():
    while True:
        try:worked=library_scan_step() if library_scan_running() else False
        except Exception:
            logging.exception('Library scan deferred');worked=False
        LIBRARY_SCAN_WAKE.wait(.2 if worked else 15);LIBRARY_SCAN_WAKE.clear()

def scan_status():
    now=int(time.time())
    with db() as c:
        c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
        data=dict(c.execute("""SELECT count(*) total,
            sum(CASE WHEN a.state IN ('verified','partial','unmatched','too_large') THEN 1 ELSE 0 END) reviewed,
            sum(CASE WHEN v.state='complete' THEN 1 ELSE 0 END) complete,
            sum(CASE WHEN v.state='missing' THEN 1 ELSE 0 END) missing,
            sum(CASE WHEN a.state='unmatched' THEN 1 ELSE 0 END) unmatched,
            sum(CASE WHEN a.state IN ('partial','too_large') THEN 1 ELSE 0 END) partial,
            sum(CASE WHEN a.state='retry' THEN 1 ELSE 0 END) retry,
            sum(CASE WHEN v.state='missing' THEN v.missing ELSE 0 END) missing_issues
            FROM series_stats s LEFT JOIN cov.attempts a ON a.publisher=s.publisher AND a.series=s.series AND a.signature=s.signature
            LEFT JOIN cov.coverage v ON v.publisher=s.publisher AND v.series=s.series AND v.signature=s.signature AND v.expires>?
            WHERE """+SCAN_WHERE,(now,)).fetchone())
    with db() as c:
        c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
        offline=c.execute("SELECT count(*) reviewed,sum(CASE WHEN o.state='matched' THEN 1 ELSE 0 END) matched FROM series_stats s JOIN cov.offline_scan o ON o.publisher=s.publisher AND o.series=s.series AND o.signature=s.signature AND o.snapshot=? WHERE "+SCAN_WHERE,(gcd_local.SNAPSHOT,)).fetchone()
        data['offline_reviewed']=offline['reviewed'];data['offline_matched']=offline['matched']
    data={k:int(v or 0) for k,v in data.items()}
    data['offline_snapshot']=gcd_local.SNAPSHOT if gcd_local.ready() else None
    with comicvine.connection() as c: calls=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c: data['priority_queued']=c.execute('SELECT count(*) FROM page_lookup_queue').fetchone()[0]
    data.update(SCAN_STATE);data.update(calls_last_hour=calls,api_limit=comicvine.HOUR_LIMIT,background_limit=SCAN_BACKGROUND_LIMIT,pending=data['total']-data['reviewed'])
    return data
OFFLINE_STATE={'running':False,'last':0}
def offline_scan_loop():
    while True:
        if not gcd_local.ready():time.sleep(60);continue
        try:
            with db() as c:
                c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
                pending=[dict(x) for x in c.execute("SELECT s.publisher,s.series,s.signature FROM series_stats s LEFT JOIN cov.offline_scan o ON o.publisher=s.publisher AND o.series=s.series AND o.signature=s.signature AND o.snapshot=? WHERE "+SCAN_WHERE+" AND o.state IS NULL ORDER BY s.publisher,s.series LIMIT 600",(gcd_local.SNAPSHOT,))]
                if not pending:
                    OFFLINE_STATE.update(running=False,last=int(time.time()));time.sleep(30);continue
                OFFLINE_STATE.update(running=True,last=int(time.time()))
                gc=gcd_local.conn()
                try:
                    outcomes=[]
                    tracked_map={(x['publisher'],x['series']):x['value']['volume'] for x in new_series.tracked()}
                    with comicvine.connection() as cvdb:volumes_map={r[0]:json.loads(r[1]) for r in cvdb.execute("SELECT key,value FROM cached WHERE kind='volume-search' AND expires>?",(int(time.time()),))}
                    for item in pending:
                        pub,series=item['publisher'],item['series']
                        rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
                        if not rows or len(rows)>10000:continue
                        canonical=tracked_map.get((pub,series))
                        if not canonical:
                            title,year=comicvine.clean_series(series)
                            candidates=[v for v in volumes_map.get(comicvine.norm(title),[]) if comicvine.publisher(v['publisher']['name'])==comicvine.publisher(pub) and str(v.get('start_year'))==str(year)]
                            canonical=candidates[0] if len(candidates)==1 else None
                        result=gcd_local.gaps(pub,series,rows,canonical,gc)
                        state='matched' if result is not None else 'unmatched'
                        if result:save_coverage(pub,series,result,rows)
                        outcomes.append((pub,series,item['signature'],gcd_local.SNAPSHOT,state))
                    with sqlite3.connect(COVERAGE_DB,timeout=10) as cov:cov.executemany('INSERT OR REPLACE INTO offline_scan VALUES (?,?,?,?,?)',outcomes)
                finally:gc.close()
            time.sleep(.2)
        except Exception:
            logging.exception('Offline GCD coverage deferred');OFFLINE_STATE.update(running=False);time.sleep(30)
def scan_loop():
    while True:
        delay=SCAN_INTERVAL
        try:
            if library_scan_running():
                worked=library_scan_step()
                LIBRARY_SCAN_WAKE.wait(.2 if worked else 15);LIBRARY_SCAN_WAKE.clear()
                continue
            if gcd_local.ready() and OFFLINE_STATE['running']:
                SCAN_STATE.update(state='offline',current=None,next_at=int(time.time())+30);LIBRARY_SCAN_WAKE.wait(30);LIBRARY_SCAN_WAKE.clear();continue
            if not comicvine.KEY.is_file():
                SCAN_STATE.update(state='unconfigured',current=None,next_at=None);LIBRARY_SCAN_WAKE.wait(300);LIBRARY_SCAN_WAKE.clear();continue
            with comicvine.connection() as c:
                calls=c.execute('SELECT count(*) FROM calls WHERE at>?',(int(time.time())-3600,)).fetchone()[0]
            with sqlite3.connect(COVERAGE_DB,timeout=3) as c:priority_due=c.execute('SELECT 1 FROM page_lookup_queue WHERE priority>0 AND next_at<=? LIMIT 1',(int(time.time()),)).fetchone()
            if priority_due:
                SCAN_STATE.update(state='waiting',current=None,next_at=int(time.time())+15);LIBRARY_SCAN_WAKE.wait(15);LIBRARY_SCAN_WAKE.clear();continue
            if calls>=comicvine.HISTORICAL_LIMIT or comicvine.cache_get('provider','pause'):
                SCAN_STATE.update(state='rate_limit',current=None,next_at=int(time.time())+60);LIBRARY_SCAN_WAKE.wait(60);LIBRARY_SCAN_WAKE.clear();continue
            with db() as c:
                c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
                pending=c.execute("""SELECT s.publisher,s.series,s.signature,s.file_count FROM series_stats s
                    LEFT JOIN cov.attempts a ON a.publisher=s.publisher AND a.series=s.series AND a.signature=s.signature
                    WHERE """+SCAN_WHERE+""" AND (a.state IS NULL OR a.retry_after<=?)
                    ORDER BY CASE WHEN a.state IS NULL THEN 0 ELSE 1 END, s.year DESC, s.file_count ASC, s.series COLLATE NOCASE LIMIT 50""",(int(time.time()),)).fetchall()
                x=pending[0] if pending else None
                if x:
                    pub=x['publisher'];series=x['series']
                    rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
            if not x:
                SCAN_STATE.update(state='caught_up',current=None,next_at=int(time.time())+300);LIBRARY_SCAN_WAKE.wait(300);LIBRARY_SCAN_WAKE.clear();continue
            SCAN_STATE.update(state='checking',current=series,next_at=None)
            # First reuse authoritative local coverage. Only unknown or
            # incomplete metadata needs the historical provider worker.
            local=series_gap_result(pub,series,rows,cached_only=True) if len(rows)<=2000 else {}
            if local_coverage_sufficient(local):result=local
            else:
                prefetch_due_cv([dict(item) for item in pending],comicvine.HISTORICAL_LIMIT)
                known=canonical_volume(pub,series,new_series.tracking(pub,series)) if len(rows)<=2000 else None
                result={'state':'too_large'} if len(rows)>2000 else comicvine.series_gaps(rows,volume=known)
            if rows:save_coverage(pub,series,result,rows)
            SCAN_STATE.update(state='waiting',current=series,next_at=int(time.time())+delay)
        except Exception:
            logging.exception('Background coverage check failed');delay=300;SCAN_STATE.update(state='retry',current=None,next_at=int(time.time())+delay)
        LIBRARY_SCAN_WAKE.wait(delay);LIBRARY_SCAN_WAKE.clear()
def remember_cached_coverage():
    try:
        with comicvine.connection() as cv:
            keys={r[0] for r in cv.execute("SELECT key FROM cached WHERE kind='volume-search' AND expires>?",(int(time.time()),))}
        tracked={(x['publisher'],x['series']):x['value'].get('volume') for x in new_series.tracked()}
        with db() as c:
            series=[(r['publisher'],r['series']) for r in c.execute('SELECT publisher,series FROM series_stats')]
            seeded=comicvine.seed_known_volume_bindings(series)
            if seeded:logging.info('Retained %s exact cached Comic Vine volume identities',seeded)
            for pub,s in series:
                volume=tracked.get((pub,s))
                if comicvine.norm(comicvine.clean_series(s)[0]) not in keys and not (volume and comicvine.cache_get('series-issues',str(volume['id'])) is not None):continue
                rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 2001',(pub,s))]
                if rows and len(rows)<=2000:
                    result=merge_registered_issue_gaps(pub,s,rows,comicvine.series_gaps(rows,cached_only=True,volume=volume))
                    persist_visible_coverage(pub,s,result,rows)
    except Exception:logging.exception('Cached coverage refresh failed')
def make_index():
    global INDEX_ERROR
    if not INDEX_LOCK.acquire(False):return
    temp=DATA/('index-'+str(os.getpid())+'.tmp')
    try:
        if not ROOT.is_dir():raise RuntimeError('Comic library unavailable')
        if temp.exists():temp.unlink()
        c=sqlite3.connect(temp)
        c.executescript("""PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE comics(id TEXT UNIQUE NOT NULL, rel TEXT UNIQUE NOT NULL, publisher TEXT NOT NULL, series TEXT NOT NULL, title TEXT NOT NULL, year INTEGER, format TEXT NOT NULL);
        CREATE VIRTUAL TABLE search USING fts5(title,series,publisher,tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE summary(key TEXT PRIMARY KEY,value TEXT NOT NULL);""")
        rows=[];total=0;total_bytes=0;errors=[]
        def flush():
            nonlocal total
            c.executemany('INSERT INTO comics VALUES (?,?,?,?,?,?,?)',rows);total+=len(rows);rows.clear()
        for d,dirs,files in os.walk(ROOT,followlinks=False,onerror=lambda e:errors.append(str(e))):
            dirs[:]=[x for x in dirs if not (pathlib.Path(d)/x).is_symlink()]
            parts=pathlib.Path(d).relative_to(ROOT).parts
            if not parts:continue
            for f in files:
                suffix=pathlib.Path(f).suffix.lower()
                if suffix not in EXT:continue
                p=pathlib.Path(d)/f
                if p.is_symlink():continue
                try:total_bytes+=p.stat().st_size
                except OSError as exc:errors.append(str(exc));continue
                rel=p.relative_to(ROOT).as_posix()
                publisher=parts[0];series=parts[1] if len(parts)>1 else publisher;title=p.stem
                ident=hashlib.sha256(rel.encode('utf-8','surrogateescape')).hexdigest()[:32]
                rows.append((ident,rel,publisher,series,title,year_for(title,series),suffix[1:].upper()))
                if len(rows)>=4096:flush()
        flush()
        if errors:raise RuntimeError('Incomplete library scan; keeping prior index')
        if not total and DB.exists():
            # A brand-new empty library is valid; never replace a populated
            # index with an empty scan if a storage mount has disappeared.
            with sqlite3.connect('file:'+str(DB)+'?mode=ro',uri=True,timeout=3) as prior:
                if prior.execute('SELECT 1 FROM comics LIMIT 1').fetchone():
                    raise RuntimeError('Incomplete library scan; keeping prior index')
        c.executescript("""INSERT INTO search(rowid,title,series,publisher) SELECT rowid,title,series,publisher FROM comics;
          CREATE INDEX comic_pub_year ON comics(publisher,year DESC,title COLLATE NOCASE,id);
          CREATE INDEX comic_year ON comics(year DESC,title COLLATE NOCASE,id);
          CREATE INDEX comic_title ON comics(title COLLATE NOCASE,id);""")
        rebuild_series_stats(c)
        for key,value in [('total',total),('total_bytes',total_bytes),('indexed_at',int(time.time()))]:c.execute('INSERT INTO summary VALUES (?,?)',(key,str(value)))
        c.commit();assert c.execute('PRAGMA quick_check').fetchone()[0]=='ok';c.close()
        os.chmod(temp,0o600);os.replace(temp,DB);INDEX_ERROR=None
        logging.info('Indexed %d comics',total)
    except Exception as e:
        INDEX_ERROR=str(e);logging.exception('Index update failed')
        if temp.exists():temp.unlink()
    finally:INDEX_LOCK.release()

def db():
    if not DB.exists():raise OSError('Library index is building')
    c=sqlite3.connect('file:'+str(DB)+'?mode=ro',uri=True,timeout=3);c.row_factory=sqlite3.Row;return c

def record(ident):
    if not re.fullmatch(r'[a-f0-9]{32}',ident):raise KeyError()
    with db() as c:
        row=c.execute('SELECT * FROM comics WHERE id=?',(ident,)).fetchone()
    if not row:raise KeyError()
    p=(ROOT/row['rel']).resolve(strict=True)
    if ROOT not in p.parents or not p.is_file():raise KeyError()
    return dict(row),p

def public(row):
    result=dict(row);result.pop('rel',None);return result

def natural(s):
    return [int(v) if v.isdigit() else v.casefold() for v in re.split(r'(\d+)',s)]

def bounded(cmd,limit=MAX_PAGE,timeout=30):
    # Drain stdout safely; never permit an unlimited archive expansion.
    p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
    buffer=bytearray();deadline=time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(p.stdout,selectors.EVENT_READ)
            while True:
                left=deadline-time.monotonic()
                if left<=0:raise TimeoutError('Archive timed out')
                if not sel.select(left):raise TimeoutError('Archive timed out')
                b=os.read(p.stdout.fileno(),65536)
                if not b:break
                buffer.extend(b)
                if len(buffer)>limit:raise ValueError('Page exceeds safe size')
        if p.wait(timeout=max(0.1,deadline-time.monotonic()))!=0:raise OSError('Archive could not be read')
        return bytes(buffer)
    finally:
        if p.poll() is None:p.kill();p.wait()
        p.stdout.close()

def read_rar_member(path,member,expected,limit=MAX_PAGE,timeout=35):
    # libarchive handles most RARs, but a small subset triggers decoder
    # errors even though the archive is intact. Optional separate decoder
    # streams exactly one named member, never extracts onto disk.
    try:return bounded([sys.executable,str(BASE/'rar-read.py'),str(path),member],limit,timeout)
    except OSError:
        decoder=shutil.which('unrar')
        if not decoder or any(c in member for c in ('*','?','\r','\n')):raise
        data=bounded([decoder,'p','-inul','-p-','-c-','--',str(path),member],limit,timeout)
        if len(data)!=expected:raise OSError('RAR fallback member length mismatch')
        return data

def archive_listing(path):
    # The libarchive listing can fail on valid legacy solid RARs before
    # any image header is returned. Fall back to exact technical headers
    # from the independent reader without extracting any files.
    try:return bounded(['7z','l','-slt','-ba','--',str(path)],16*1024*1024,20).decode('utf8','replace')
    except OSError:
        decoder=shutil.which('unrar')
        if pathlib.Path(path).suffix.lower()!='.cbr' or not decoder:raise
        listing=bounded([decoder,'lt','-c-','-p-','--',str(path)],16*1024*1024,20).decode('utf8','replace')
        entries=[]
        for block in re.split(r'\r?\n\r?\n',listing):
            fields={}
            for line in block.splitlines():
                m=re.fullmatch(r'\s*(Name|Type|Size|Flags):\s*(.+)',line)
                if m:fields[m[1]]=m[2]
            name=fields.get('Name',''); size=fields.get('Size','')
            if fields.get('Type')!='File' or not name or not size.isdigit() or not 0<int(size)<=MAX_PAGE:continue
            if 'encrypt' in fields.get('Flags','').lower() or any(c in name for c in ('*','?','\r','\n')):continue
            entries.append(f'Path = {name}\nSize = {size}\nFolder = -\nEncrypted = -\n')
            if len(entries)>20000:raise ValueError('Too many archive members')
        if not entries:raise OSError('Archive contains no readable files')
        return '\n'.join(entries)

def image_name(name):
    return pathlib.PurePosixPath(name.replace('\\','/')).suffix.lower() in IMAGES and not any(x.startswith('__MACOSX') or x.startswith('._') for x in name.replace('\\','/').split('/')) and '\n' not in name and '\r' not in name

def mislabeled_comicinfo(data):
    if not data or len(data)>4096 or not data.lstrip().startswith(b'<') or re.search(br'<!DOCTYPE|<!ENTITY',data,re.I):return False
    try:return ET.fromstring(data).tag.split('}')[-1]=='ComicInfo'
    except ET.ParseError:return False

@functools.lru_cache(maxsize=192)
def manifest(path,mtime,size):
    p=pathlib.Path(path)
    with p.open('rb') as f:header=f.read(16)
    if header.startswith(b'%PDF'):
        s=bounded(['pdfinfo',path],1024*1024,20).decode('utf8','replace')
        m=re.search(r'^Pages:\s+(\d+)',s,re.M)
        if not m:raise ValueError('Unreadable PDF')
        n=int(m.group(1))
        if not 0<n<=10000:raise ValueError('Unsupported PDF page count')
        return 'pdf',tuple(range(n))
    if header.startswith(b'PK') or zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            pages=[]
            for i in z.infolist():
                if i.is_dir() or not image_name(i.filename) or i.flag_bits&1 or not 0<i.file_size<=MAX_PAGE:continue
                if i.file_size<=4096:
                    try:
                        if mislabeled_comicinfo(z.read(i)):continue
                    except (OSError,ValueError,zipfile.BadZipFile):pass
                pages.append((i.filename,i.file_size))
            pages.sort(key=lambda x:natural(x[0]))
        kind='zip'
    elif p.suffix.lower()=='.cbt':
        with tarfile.open(p,'r:*') as t:pages=sorted([(i.name,i.size) for i in t.getmembers() if i.isfile() and image_name(i.name) and 0<i.size<=MAX_PAGE],key=lambda x:natural(x[0]))
        kind='tar'
    else:
        text=archive_listing(path)
        pages=[]
        for block in re.split(r'\r?\n\r?\n',text):
            kv=dict(line.split(' = ',1) for line in block.splitlines() if ' = ' in line)
            name=kv.get('Path','');n=kv.get('Size','')
            if image_name(name) and kv.get('Folder')!='+' and kv.get('Encrypted')!='+' and n.isdigit() and 0<int(n)<=MAX_PAGE:
                if int(n)<=4096:
                    try:
                        cmd=[sys.executable,str(BASE/'rar-read.py'),path,name] if p.suffix.lower()=='.cbr' else ['7z','x','-so','-spd','-y','--',path,name]
                        if mislabeled_comicinfo(read_rar_member(path,name,int(n),4096,20) if p.suffix.lower()=='.cbr' else bounded(cmd,4096,20)):continue
                    except (OSError,ValueError,KeyError,TimeoutError):pass
                pages.append((name,int(n)))
        pages.sort(key=lambda x:natural(x[0]));kind='7z'
    if not pages or len(pages)>10000:raise ValueError('No readable image pages')
    return kind,tuple(pages)

def get_manifest(p):
    st=p.stat();return manifest(str(p),st.st_mtime_ns,st.st_size)

def archive_page_bytes(p,n,thumb=False):
    kind,items=get_manifest(p)
    if not 0<=n<len(items):raise KeyError()
    if kind=='pdf':
        data=bounded(['pdftoppm','-f',str(n+1),'-l',str(n+1),'-scale-to','384' if thumb else '2200','-jpeg','-singlefile',str(p)],MAX_PAGE,35)
    else:
        member,size=items[n]
        if kind=='zip':
            with zipfile.ZipFile(p) as z:
                with z.open(member) as f:data=f.read(MAX_PAGE+1)
        elif kind=='tar':
            with tarfile.open(p,'r:*') as t:
                f=t.extractfile(member)
                if f is None:raise ValueError('Unreadable page')
                with f:data=f.read(MAX_PAGE+1)
        else:
            if p.suffix.lower()=='.cbr':data=read_rar_member(p,member,size,MAX_PAGE,35)
            else:data=bounded(['7z','x','-so','-spd','-y','--',str(p),member],MAX_PAGE,35)
    if len(data)>MAX_PAGE:raise ValueError('Page exceeds safe size')
    return data

def render(p,n,thumb=False):
    data=archive_page_bytes(p,n,thumb)
    try:
        with Image.open(io.BytesIO(data)) as im:
            im=ImageOps.exif_transpose(im);im.thumbnail((384,576) if thumb else (2200,3200))
            im=im.convert('RGB')
            out=io.BytesIO();im.save(out,'JPEG',quality=84 if thumb else 92,optimize=True);return out.getvalue()
    except Image.DecompressionBombError:
        # Large JPEGs are downsampled before decode inside a resource-limited
        # process; all original archives and the normal pixel limit stay intact.
        if not data.startswith(b'\xff\xd8'):raise
        out=subprocess.run([sys.executable,str(BASE/'render-large-jpeg.py'),'thumb' if thumb else 'page'],input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=25,check=True).stdout
        if not out.startswith(b'\xff\xd8') or len(out)>MAX_PAGE:raise ValueError('Invalid downsampled JPEG')
        return out


def bundle_same_issue_images(a,b):
    # Only used for an unmatched later-dated digital scan with an exact
    # numbered, verified sibling. Compare covers and several sequential
    # interior pages, not filenames alone. Bounded and no OCR/network.
    import math
    def signature(p,i):
        with Image.open(io.BytesIO(render(p,i,True))) as im:
            return list(im.convert('L').resize((24,24),Image.Resampling.BILINEAR).getdata())
    def correlation(x,y):
        xx=[x[r*24+c] for r in range(2,22) for c in range(2,22)]
        avg=sum(xx)/len(xx);xx=[v-avg for v in xx];aa=sum(v*v for v in xx)
        if aa<400*25:return -1
        best=-1
        for dx in range(-2,3):
            for dy in range(-2,3):
                yy=[y[(r+dy)*24+c+dx] for r in range(2,22) for c in range(2,22)]
                avg=sum(yy)/len(yy);yy=[v-avg for v in yy];bb=sum(v*v for v in yy)
                if bb>=400*25:best=max(best,sum(u*v for u,v in zip(xx,yy))/math.sqrt(aa*bb))
        return best
    na=len(get_manifest(a)[1]);nb=len(get_manifest(b)[1])
    if min(na,nb)<8 or abs(na-nb)>max(3,int(max(na,nb)*.15)):return False
    if correlation(signature(a,0),signature(b,0))<.93:return False
    aa=[signature(a,i) for i in range(1,min(12,na))];bb=[signature(b,i) for i in range(1,min(12,nb))]
    # One consistent page offset handles a cover/advertising insert while
    # requiring four independent matching pages in the real sequence.
    for offset in range(-2,3):
        matches=0
        for i,x in enumerate(aa):
            j=i+offset
            if 0<=j<len(bb) and correlation(x,bb[j])>=.62:matches+=1
        if matches>=4:return True
    return False

def bundle_copy_quality(p):
    # Compare actual original image dimensions, not compressed byte size
    # or a resized reader thumbnail. Sample interior pages only; the cover
    # alone is not representative. Use a bounded sample of up to three.
    kind,pages=get_manifest(p)
    count=len(pages)
    indices=sorted({min(count-1,max(0,int((count-1)*fraction))) for fraction in (.2,.5,.8)})
    widths=[]
    for n in indices:
        data=archive_page_bytes(p,n)
        with Image.open(io.BytesIO(data)) as im:
            w,h=im.size
            im.verify()
            widths.append(min(w,h))
    widths.sort()
    # PDF rendering is standardized rather than true embedded raster
    # resolution; do not present output resolution as source quality.
    return {'pages':count,'resolution':0 if kind=='pdf' else widths[len(widths)//2]}

class SummaryText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.parts=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):self.skip+=1
        elif tag in ('p','br','div','li'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style'):self.skip=max(0,self.skip-1)
        elif tag in ('p','div','li'):self.parts.append('\n')
    def handle_data(self,data):
        if not self.skip:self.parts.append(data)

def plain_summary(value):
    # Preserve ordinary line breaks and strip HTML markup, never render markup.
    if not value:return ''
    if re.search(r'<(?:/?[a-zA-Z][^>]*?)>',value):
        parser=SummaryText();parser.feed(value);value=''.join(parser.parts)
    return '\n\n'.join(x.strip() for x in re.split(r'\n\s*\n',value) if x.strip())[:6000]

XML_LIMIT=256*1024
def is_comicinfo(name):
    return pathlib.PurePosixPath(name.replace('\\','/')).name.casefold()=='comicinfo.xml' and '\n' not in name and '\r' not in name and not name.startswith('__MACOSX/')

@functools.lru_cache(maxsize=1024)
def embedded_metadata(path,mtime,size):
    p=pathlib.Path(path)
    data=None
    try:
        with p.open('rb') as f:header=f.read(16)
        if header.startswith(b'%PDF'):
            return {}
        if header.startswith(b'PK') or zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                info=next((i for i in z.infolist() if not i.is_dir() and is_comicinfo(i.filename) and not i.flag_bits&1 and 0<i.file_size<=XML_LIMIT),None)
                if info:
                    with z.open(info) as f:data=f.read(XML_LIMIT+1)
        elif p.suffix.lower()=='.cbt':
            with tarfile.open(p,'r:*') as t:
                info=next((i for i in t if i.isfile() and is_comicinfo(i.name) and 0<i.size<=XML_LIMIT),None)
                if info:
                    f=t.extractfile(info)
                    if f:
                        with f:data=f.read(XML_LIMIT+1)
        else:
            listing=archive_listing(path)
            for block in re.split(r'\r?\n\r?\n',listing):
                kv=dict(line.split(' = ',1) for line in block.splitlines() if ' = ' in line)
                name=kv.get('Path','');n=kv.get('Size','')
                if is_comicinfo(name) and kv.get('Folder')!='+' and kv.get('Encrypted')!='+' and n.isdigit() and 0<int(n)<=XML_LIMIT:
                    cmd=[sys.executable,str(BASE/'rar-read.py'),path,name] if p.suffix.lower()=='.cbr' else ['7z','x','-so','-spd','-y','--',path,name]
                    data=read_rar_member(path,name,int(n),XML_LIMIT,20) if p.suffix.lower()=='.cbr' else bounded(cmd,XML_LIMIT,20);break
        if not data or len(data)>XML_LIMIT:return {}
        # Reject DTD/entity declarations, including UTF-16 encoded input.
        if re.search(br'<!\s*(?:DOCTYPE|ENTITY)\b',data.replace(b'\0',b''),re.I):return {}
        root=ET.fromstring(data)
        fields={'Title':'issue_title','Summary':'summary','Number':'issue_number','Writer':'writer','Penciller':'penciller','Inker':'inker','Colorist':'colorist','CoverArtist':'cover_artist','Month':'month','Year':'year','Day':'day','Genre':'genre','Series':'series','Volume':'volume','Publisher':'publisher'}
        result={}
        for child in root:
            key=fields.get(child.tag.rsplit('}',1)[-1])
            if key and child.text and child.text.strip():
                val=plain_summary(child.text) if key=='summary' else child.text.strip()[:300]
                if val:result[key]=val
        if result:result['source']='ComicInfo.xml'
        return result
    except (OSError,ValueError,ET.ParseError,zipfile.BadZipFile,tarfile.TarError,TimeoutError,subprocess.SubprocessError,RuntimeError):
        return {}

def details(row,p):
    st=p.stat();meta=embedded_metadata(str(p),st.st_mtime_ns,st.st_size)
    return dict(public(row),metadata=meta)

def cover(p,ident):
    st=p.stat();key=ident+'-'+hex(st.st_mtime_ns)[2:]+'-'+str(st.st_size)+'.jpg'
    dest=COVERS/key
    if dest.exists():return dest.read_bytes()
    d=render(p,0,True)
    # Cache only first pages; bounded by capped count, no source mutation.
    if len(d)<=1024*1024:
        fd,tmp=tempfile.mkstemp(dir=COVERS,suffix='.tmp')
        try:
            with os.fdopen(fd,'wb') as f:f.write(d)
            os.replace(tmp,dest)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
    return d

def cleanup_cache():
    try:
        files=sorted((p for p in COVERS.glob('*.jpg') if p.is_file()),key=lambda p:p.stat().st_mtime,reverse=True)
        total=0
        for i,p in enumerate(files):
            total+=p.stat().st_size
            if i>=10000 or total>1024*1024*1024:p.unlink(missing_ok=True)
    except OSError:pass

INDEX_WAKE=threading.Event()
def index_storage_current():
    if not DB.exists():return False
    try:
        with db() as c:return c.execute("SELECT 1 FROM summary WHERE key='total_bytes'").fetchone() is not None
    except sqlite3.Error:return False

def index_loop():
    manual=os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1'
    next_cleanup=0
    while True:
        now=time.time()
        if manual:
            requested=INDEX_WAKE.is_set()
            INDEX_WAKE.clear()
            changed=downloads.OUT.is_dir() and (not DB.exists() or downloads.OUT.stat().st_mtime>DB.stat().st_mtime)
            if requested or changed or not index_storage_current() or now-DB.stat().st_mtime>21600:make_index()
            if now>=next_cleanup:cleanup_cache();next_cleanup=now+600
            INDEX_WAKE.wait(3)
        else:
            if not index_storage_current() or now-DB.stat().st_mtime>21600:make_index()
            cleanup_cache();time.sleep(600)


def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def filing_series_equivalent(a,b):
    # A literal ampersand and the word "and" are equivalent only for the same title.
    return getcomics.title_equivalent(re.sub(r'&',' and ',a),re.sub(r'&',' and ',b))

# Known, catalog-scoped printed title variants. Do not accept arbitrary
# prefixes, removed words, different publishers, years or issue numbers.
SINGLE_TITLE_ALIASES=(
    ('marvel',2026,'Wade Wilson: Deadpool',('Wade Wilson: Deadpool',),('Wade Wilson: Deadpool','Wade Wilson')),
    ('dccomics',2026,'DC x Sonic the Hedgehog: Metal Legion',('DC x Sonic the Hedgehog: Metal Legion','DC x Sonic the Hedgehog: The Metal Legion'),('DC x Sonic the Hedgehog: Metal Legion','DC x Sonic the Hedgehog: The Metal Legion')),
    ('marvel',2026,'Marvel Zombies: War Zone',('Marvel Zombies: War Zone',),('Marvel Zombies: War Zone','Marvel Zombies')),
    ('marvel',2026,'Star Wars: The Book of Boba Fett',('Star Wars: The Book of Boba Fett',),('Star Wars: The Book of Boba Fett','Star Wars')),
)
# These two verified scan batches omit the subtitle in ComicInfo Series.
# Because franchise names can identify unrelated volumes, only accept their
# short aliases with the exact registered GCD volume, issue sale month, and
# previously matched full-title source filename and page. Never generalize
# this to an arbitrary prefix match.
SINGLE_TRUNCATED_ALIASES={
    'marvelzombieswarzone':(240104,'marvelzombies','marvel-zombies-war-zone'),
    'starwarsthebookofbobafett':(240280,'starwars','star-wars-the-book-of-boba-fett'),
}
def verified_truncated_single(meta,target,match):
    rule=SINGLE_TRUNCATED_ALIASES.get(comicvine.title_key(match['title']))
    if not rule or comicvine.title_key(comicvine.clean_series(meta.get('series',''))[0])!=rule[1]:return False
    pub,series,num,year=(target.get(k) for k in ('publisher','series','number','year'))
    if match['series_id']!=rule[0] or str(meta.get('volume') or '')!=str(match['start_year']):return False
    tracked=new_series.tracking(pub,series) or {}
    if tracked.get('gcd_id')!=rule[0]:return False
    check=new_series.source_check(pub,series,num) or {}
    if check.get('state')!='matched':return False
    if check.get('filename')!=f"{match['title']} Issue {num.zfill(3)} ({year}).cbz":return False
    parsed=urllib.parse.urlsplit(check.get('page') or '')
    if parsed.scheme!='https' or parsed.netloc!='getcomics.org' or parsed.path!=f"/marvel/{rule[2]}-{num}-{year}/" or parsed.query or parsed.fragment:return False
    try:
        with gcd_local.conn() as c:
            row=c.execute('SELECT on_sale_date,on_sale_uncertain FROM issue WHERE id=? AND series_id=?',(match['issue_id'],rule[0])).fetchone()
        return bool(row and not row['on_sale_uncertain'] and int(str(row['on_sale_date'])[5:7])==int(meta.get('month') or 0))
    except (sqlite3.Error,OSError,ValueError,TypeError):return False

def single_alias_catalog(pub,series,num,year):
    try:year=int(year)
    except (ValueError,TypeError):return None
    n=comicvine.number(num)
    title,start=comicvine.clean_series(series)
    key=comicvine.title_key(title)
    for publisher,sy,canonical,source_titles,embedded_titles in SINGLE_TITLE_ALIASES:
        if comicvine.publisher(pub)!=publisher or year!=sy or (start is not None and start!=sy) or key not in {comicvine.title_key(x) for x in source_titles} or not n:continue
        try:match=gcd_local.release_match(canonical,n,year,[pub])
        except (sqlite3.Error,OSError,ValueError,TypeError):return None
        if match and match['start_year']==sy and comicvine.publisher(match['publisher'])==publisher and comicvine.title_key(match['title'])==comicvine.title_key(canonical):
            return match,embedded_titles
    return None

def single_alias_folder(pub,series,num,year):
    proof=single_alias_catalog(pub,series,num,year)
    if not proof:return None
    match,_=proof
    with db() as c:
        folders=[dict(r) for r in c.execute('SELECT publisher,series,file_count FROM series_stats WHERE start_year=?',(match['start_year'],)) if comicvine.publisher(r['publisher'])==comicvine.publisher(match['publisher']) and comicvine.title_key(comicvine.clean_series(r['series'])[0])==comicvine.title_key(match['title'])]
    if len(folders)!=1:return None
    return folders[0]

def single_alias_target(meta,target):
    pub,series,num,year=(target.get(k) for k in ('publisher','series','number','year'))
    if target.get('kind') in ('bundle','collection') or target.get('source_verified') or target.get('verified_bundle_titles') or not meta.get('publisher') or comicvine.publisher(meta['publisher'])!=comicvine.publisher(pub) or comicvine.number(meta.get('issue_number'))!=num or str(meta.get('year') or '')!=str(year):return None
    proof=single_alias_catalog(pub,series,num,year)
    if not proof:return None
    match,aliases=proof
    key=comicvine.title_key(comicvine.clean_series(meta.get('series',''))[0])
    if key not in {comicvine.title_key(x) for x in aliases}:return None
    if comicvine.title_key(match['title']) in SINGLE_TRUNCATED_ALIASES and key!=comicvine.title_key(match['title']) and not verified_truncated_single(meta,target,match):return None
    folder=single_alias_folder(pub,series,num,year)
    if not folder:return None
    if (pub,series)!=(folder['publisher'],folder['series']):
        # Only redirect an empty source-only placeholder; never move another
        # populated volume or merge two ambiguous canonical folders.
        if new_series.tracked_entry(pub,series):return None
        with db() as c:
            if c.execute('SELECT 1 FROM comics WHERE publisher=? AND series=? LIMIT 1',(pub,series)).fetchone():return None
        old=ROOT/pub/series
        if not old.is_dir() or old.is_symlink() or any(old.iterdir()):return None
    return {**target,'publisher':folder['publisher'],'series':folder['series']}

def issue_labeled_series_match(meta,target):
    # Some releases put "Series #19 – Story Title" in ComicInfo Series
    # rather than supplying separate Series/Number fields. Accept only an
    # exact base title, explicit same number, publisher, year, and a unique
    # known catalog issue. Never accept an arbitrary prefix or wrong issue.
    title,sy=comicvine.clean_series(target.get('series',''))
    num=target.get('number');year=str(target.get('year') or '');pub=target.get('publisher')
    m=re.fullmatch(r'(.+?)\s+#\s*0*(\d+(?:\.\d+)?)\s*(?:[-–—:]\s*.+)?',str(meta.get('series') or '').strip())
    if not m or not sy or comicvine.title_key(comicvine.clean_series(m[1])[0])!=comicvine.title_key(title) or comicvine.number(m[2])!=num:return False
    if not meta.get('publisher') or comicvine.publisher(meta['publisher'])!=comicvine.publisher(pub):return False
    if str(meta.get('year') or '')!=year:return False
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=num:return False
    try:
        with gcd_local.conn() as c:
            aliases=sorted(set(comicvine.norm(x) for x in comicvine.series_aliases(title)))
            candidates=c.execute('SELECT id FROM series WHERE publisher_key=? AND normalized IN ('+','.join('?' for _ in aliases)+') AND year=? AND year_uncertain=0',(gcd_local.publisher(pub),*aliases,sy)).fetchall()
            matches=[]
            for candidate in candidates:
                rr=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(candidate['id'],)).fetchall()
                if any(n==num and year in (str(r['key_date'] or '')[:4],str(r['on_sale_date'] or '')[:4]) for r,n,_ in gcd_local.catalog_number_rows(rr)):matches.append(candidate['id'])
            if len(matches)==1:return True
            if len(matches)>1:return False
    except (sqlite3.Error,OSError,ValueError,TypeError):pass
    # A uniquely resolved Comic Vine catalog is equally valid.
    try:
        v=canonical_volume(pub,target['series'],new_series.tracking(pub,target['series']))
        if v:
            issues=comicvine.cache_get('series-issues',str(v['id'])) or []
            return any(i.get('volume',{}).get('id')==v['id'] and comicvine.number(i.get('issue_number'))==num and year in (str(i.get('cover_date') or '')[:4],str(i.get('store_date') or '')[:4]) for i in issues)
    except (sqlite3.Error,OSError,ValueError,TypeError,KeyError):pass
    return False

def registered_issue_listing(pub,series,num,year):
    # A first-issue batch may omit release_page. Recover only a unique exact
    # listing already explicitly registered to this same publisher/series.
    regs=source_releases.registrations()
    found=[i['page'] for i in source_releases.read()['items'] if tuple(regs.get(i['page']) or ())==(pub,series) and comicvine.number(i['number'])==num and str(i['year'])==year]
    return found[0] if len(found)==1 else None

def file_into_series(src,target):
    pub=target.get('publisher');series=target.get('series');num=target.get('number');year=target.get('year')
    source_ok=False
    if target.get('source_verified') and target.get('source_page'):
        rec=source_releases.source_bundle_records().get(target['source_page'])
        run=rec['run'] if rec else {}
        route=(run.get('issue_targets') or {}).get(num)
        late_year_ok=bool(target.get('bundle_late_year') and run.get('issue_segments',{}).get(num) and not run.get('issue_year_options',{}).get(num) and year==str(run.get('end_year',0)+1))
        source_ok=bool(route and (route['publisher'],route['series'])==(pub,series) and (year=='' or isinstance(year,str) and re.fullmatch(r'(?:18|19|20)\d{2}',year) and (run['year']<=int(year)<=run['end_year'] or late_year_ok)))
        if not source_ok:raise ValueError('Source bundle identity not registered')
    if not all(isinstance(x,str) and x for x in (pub,series,num)) or not (isinstance(year,str) and re.fullmatch(r'(?:18|19|20)\d{2}',year) or (source_ok and year=='')) or comicvine.number(num)!=num:
        raise ValueError('Invalid series identity')
    if any(pathlib.Path(x).name!=x or x.startswith('.') or '/' in x or chr(92) in x for x in (pub,series)):
        raise ValueError('Invalid series path')
    if src.is_symlink() or not src.is_file() or src.resolve().parent!=downloads.OUT.resolve():raise ValueError('Staged file unavailable')
    destdir=ROOT/pub/series
    if not destdir.is_dir() or destdir.resolve()!=destdir or ROOT not in destdir.resolve().parents:raise ValueError('Series folder unavailable or unsafe')
    downloads.check_file(src,src.name)
    st=src.stat();local=embedded_metadata(str(src),st.st_mtime_ns,st.st_size)
    n=comicvine.number(local.get('issue_number'))
    if source_ok and target.get('bundle_late_year'):
        if not local.get('series') or bundle_import.title_key(local['series']) not in (target.get('verified_bundle_titles') or []) or n!=num or not local.get('publisher') or comicvine.publisher(local['publisher'])!=comicvine.publisher(pub) or str(local.get('year') or '')!=year:
            raise ValueError('Embedded following-year identity not verified')
    if n and n!=num:
        proof=target.get('bundle_tag_override')
        if not proof or not all(local.get(k)==v for k,v in proof.items()) or not proof.get('issue_title') or not target.get('verified_bundle_titles'):
            raise ValueError('Embedded issue number does not match')
    if local.get('publisher') and comicvine.publisher(local['publisher'])!=comicvine.publisher(pub) and not bundle_import.verified_original_publisher(local,pub,series,num,year):raise ValueError('Embedded publisher does not match')
    embedded_series=re.sub(r'\s*\(of\s+\d{1,4}\)\s*$','',local.get('series') or '',flags=re.I)
    if embedded_series and not filing_series_equivalent(comicvine.clean_series(embedded_series)[0],comicvine.clean_series(series)[0]):
        alias=single_alias_target(local,target)
        alias_exact=bool(alias and (alias['publisher'],alias['series'])==(pub,series))
        if bundle_import.title_key(embedded_series) not in (target.get('verified_bundle_titles') or []) and not issue_labeled_series_match(local,target) and not alias_exact:raise ValueError('Embedded series does not match')
    base=re.sub(r'\s*\((?:18|19|20)\d{2}(?:\s*[-–]\s*(?:18|19|20)\d{2})?\)\s*$','',series).strip()
    filename=f'{base} Issue {num.zfill(3)} ({year or "Year unknown"}){src.suffix.lower()}'
    if len(filename.encode('utf8'))>240:raise ValueError('Series filename is too long')
    dest=destdir/filename
    if not INDEX_LOCK.acquire(timeout=60):raise ValueError('Index is busy; staged file retained')
    own=None
    try:
        with db() as c:
            rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
        if not rows and not new_series.tracking(pub,series) and not source_ok:
            page=target.get('release_page') or registered_issue_listing(pub,series,num,year)
            item=source_releases.lookup_item(page)
            registered=source_releases.registrations().get(page)
            if not nzb.target_registered(target) and (not item or tuple(registered or ())!=(pub,series) or comicvine.number(item['number'])!=num or str(item['year'])!=year):
                raise ValueError('Series no longer indexed')
        for row in rows:
            ident=comicvine.identity(row,{})
            if ident and ident[3]==num:raise ValueError('Issue already present; staged file retained')
        if dest.exists() or dest.is_symlink():raise ValueError('Destination already exists; staged file retained')
        h=digest_file(src)
        with src.open('rb') as i,dest.open('xb') as o:
            own=os.fstat(o.fileno()).st_ino
            shutil.copyfileobj(i,o,1024*1024);o.flush();os.fsync(o.fileno())
        if digest_file(dest)!=h or digest_file(src)!=h or (src.stat().st_ino,src.stat().st_size,src.stat().st_mtime_ns)!=(st.st_ino,st.st_size,st.st_mtime_ns):
            raise ValueError('Copy verification failed')
        rel=dest.relative_to(ROOT).as_posix();ident=hashlib.sha256(rel.encode('utf-8','surrogateescape')).hexdigest()[:32]
        c=sqlite3.connect(DB,timeout=10)
        try:
            c.execute('BEGIN IMMEDIATE')
            cur=c.execute('INSERT INTO comics VALUES (?,?,?,?,?,?,?)',(ident,rel,pub,series,dest.stem,int(year) if year else None,dest.suffix[1:].upper()))
            c.execute('INSERT INTO search(rowid,title,series,publisher) VALUES (?,?,?,?)',(cur.lastrowid,dest.stem,series,pub))
            c.execute("UPDATE summary SET value=CAST(value AS INTEGER)+1 WHERE key='total'");c.execute("UPDATE summary SET value=CAST(value AS INTEGER)+? WHERE key='total_bytes'",(st.st_size,))
            refresh_series_stats(c,pub,series)
            c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
        own=None
        try:
            with db() as c:updated=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 2001',(pub,series))]
            if updated and len(updated)<=2000:
                coverage=series_gap_result(pub,series,updated,cached_only=True)
                save_coverage(pub,series,coverage,updated)
                if coverage.get('state')!='matched' or coverage.get('provider') not in (None,'Comic Vine') or coverage.get('unknown_catalog') or coverage.get('unknown_local'):
                    enqueue_page_lookup(pub,series,priority=0)
        except Exception:logging.warning('Coverage refresh deferred after filing')
        # Remove staging only after the destination and index are committed and the source remains unchanged.
        if (src.stat().st_ino,src.stat().st_size,src.stat().st_mtime_ns)==(st.st_ino,st.st_size,st.st_mtime_ns):
            try:src.unlink()
            except OSError:logging.warning('Filed %s; staging retained',ident)
        logging.info('Filed verified issue %s in existing series',ident)
        return dest
    except Exception:
        # Never delete preexisting user files. Remove only our failed, unindexed destination copy.
        if own is not None:
            try:
                if dest.stat().st_ino==own and src.is_file():dest.unlink()
            except OSError:pass
        raise
    finally:INDEX_LOCK.release()

def file_collection(src,target):
    item=next((i for i in source_releases.read().get('extras',[]) if i['page']==target.get('release_page') and i.get('kind')=='collection'),None)
    if not item or safe_release_name(item['title'])!=target.get('series') or str(item['year'])!=target.get('year'):raise ValueError('Collection identity no longer verified')
    if src.is_symlink() or not src.is_file() or src.resolve().parent!=downloads.OUT.resolve():raise ValueError('Staged file unavailable')
    downloads.check_file(src,src.name);render(src,0,True)
    st=src.stat();meta=embedded_metadata(str(src),st.st_mtime_ns,st.st_size)
    pub=target.get('publisher') or meta.get('publisher')
    if not pub:raise ValueError('Collection publisher unverified; file held safely')
    if meta.get('publisher') and comicvine.publisher(meta['publisher'])!=comicvine.publisher(pub):raise ValueError('Embedded publisher does not match collection')
    pub=safe_release_name(pub);title=safe_release_name(item['title']);series=title+' [Collection]'
    folder=ROOT/pub/series;dest=folder/(title+src.suffix.lower())
    if folder.resolve()!=folder or ROOT not in folder.parents or len(dest.name.encode())>240:raise ValueError('Unsafe collection folder')
    if not INDEX_LOCK.acquire(timeout=60):raise ValueError('Index busy; file retained')
    own=None
    try:
        if dest.exists() or dest.is_symlink():raise ValueError('Collection already present')
        folder.mkdir(parents=True,exist_ok=True)
        if folder.resolve()!=folder:raise ValueError('Unsafe collection folder')
        h=digest_file(src)
        with src.open('rb') as i,dest.open('xb') as o:
            own=os.fstat(o.fileno()).st_ino;shutil.copyfileobj(i,o,1024*1024);o.flush();os.fsync(o.fileno())
        if digest_file(dest)!=h or digest_file(src)!=h:raise ValueError('Collection copy verification failed')
        rel=dest.relative_to(ROOT).as_posix();ident=hashlib.sha256(rel.encode('utf8','surrogateescape')).hexdigest()[:32]
        c=sqlite3.connect(DB,timeout=10)
        try:
            c.execute('BEGIN IMMEDIATE');cur=c.execute('INSERT INTO comics VALUES (?,?,?,?,?,?,?)',(ident,rel,pub,series,dest.stem,int(item['year']),dest.suffix[1:].upper()))
            c.execute('INSERT INTO search(rowid,title,series,publisher) VALUES (?,?,?,?)',(cur.lastrowid,dest.stem,series,pub));c.execute("UPDATE summary SET value=CAST(value AS INTEGER)+1 WHERE key='total'");c.execute("UPDATE summary SET value=CAST(value AS INTEGER)+? WHERE key='total_bytes'",(st.st_size,));refresh_series_stats(c,pub,series);c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
        own=None
        try:source_releases.register(item['page'],pub,series)
        except (sqlite3.Error,OSError):logging.warning('Collection registration deferred; indexed file retained')
        if src.stat().st_ino==st.st_ino and src.stat().st_size==st.st_size:src.unlink()
        return {'filed':True,'filename':dest.name,'location':str(dest),'collection_id':ident,'error':None,'target':{**target,'publisher':pub,'series':series}}
    except Exception:
        if own is not None:
            try:
                if dest.stat().st_ino==own and src.is_file():dest.unlink()
            except OSError:pass
        raise
    finally:INDEX_LOCK.release()

BUNDLE_FILING_REV=39
def verified_archive_identity(path,meta,name,preferred):
    # A locally reviewed printed indicia is independent evidence. An exact
    # hash binds a review to the original archive bytes; never infer solely
    # from a conflicting filename, and never publish personal evidence data.
    if not preferred or preferred.get('source_only') or not preferred.get('numbers'):return None
    try:
        evidence_path=DB.parent/'verified-bundle-identities.json'
        if not evidence_path.is_file():return None
        records=json.loads(evidence_path.read_text())
        candidates=[r for r in records.values() if r.get('filename')==name and bundle_import.title_key(r.get('parent_title') or r.get('title')) in bundle_import.bundle_keys(preferred)]
        if not candidates:return None
        h=digest_file(path);r=records.get(h)
        if not r or r not in candidates:return None
        n=comicvine.number(r.get('number'));y=str(r.get('year') or '')
        if r.get('parent_title'):
            # A reviewed cover can establish an entirely different bonus
            # edition. Bind the proof to the exact archive and parent run;
            # do not pretend this supplies an absent numbered issue.
            if str(r.get('parent_series_id')) not in {str(v).removeprefix('gcd:') for v in (preferred.get('issue_segments') or {}).values()}:return None
            if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=n:return None
            if meta.get('year') and str(meta['year'])!=y:return None
            with gcd_local.conn() as c:
                rows=c.execute('SELECT s.*,i.number,i.title AS story_title,i.key_date,i.on_sale_date FROM series s JOIN issue i ON i.series_id=s.id WHERE i.id=? AND s.id=?',(int(r['issue_id']),int(r['series_id']))).fetchall()
            if len(rows)!=1:return None
            q=rows[0]
            if (bundle_import.title_key(q['name'])!=bundle_import.title_key(r['title']) or comicvine.publisher(q['publisher'])!=comicvine.publisher(r['publisher'])
                or comicvine.number(q['number'])!=n or y not in {str(q[k] or '')[:4] for k in ('key_date','on_sale_date')}
                or bundle_import.title_key(q['story_title']) not in bundle_import.bundle_keys(preferred)):return None
            if meta.get('publisher') and comicvine.publisher(meta['publisher'])!=comicvine.publisher(q['publisher']):return None
            if meta.get('series') and bundle_import.title_key(meta['series'])!=bundle_import.title_key(q['name']):return None
            with db() as c:
                folders=[dict(v) for v in c.execute('SELECT publisher,series,start_year,file_count FROM series_stats WHERE start_year=?',(q['year'],)) if bundle_import.title_key(v['series'])==bundle_import.title_key(q['name']) and comicvine.publisher(v['publisher'])==comicvine.publisher(q['publisher'])]
            if len(folders)>1:return None
            if folders:folder=folders[0]
            else:
                value={'id':'gcd:'+str(q['id']),'gcd_id':q['id'],'title':q['name'],'publisher':q['publisher'],'start_year':q['year'],'release':'','cover':'','count':q['issue_count'],'volume':None}
                folder=register_new_series(value['id'],verified=value,followed=False)
            return {'publisher':folder['publisher'],'series':folder['series'],'number':n,'year':y,'verified_bundle_titles':[bundle_import.title_key(q['name'])],'verified_cross_series_bonus':True}
        route=(preferred.get('issue_targets') or {}).get(n) or preferred
        options=(preferred.get('issue_year_options') or {}).get(n) or []
        printed=r.get('printed_date')
        # A reviewed printed indicia can correct an incomplete/wrong
        # catalog date, but only for this exact digest, series/issue ID,
        # explicitly recorded prior catalog dates, and advertised interval.
        reviewed_date=bool(printed and re.fullmatch(r'(?:18|19|20)\d{2}-(?:0[1-9]|1[0-2])',str(printed)) and str(printed)[:4]==y
            and preferred['year']<=int(y)<=preferred['end_year']
            and str((preferred.get('issue_segments') or {}).get(n))=='gcd:'+str(r['series_id'])
            and 'catalog_key_date' in r and 'catalog_on_sale_date' in r)
        if n not in preferred['numbers'] or (y not in options and not reviewed_date) or comicvine.publisher(r.get('publisher'))!=comicvine.publisher(route['publisher']):return None
        if meta.get('series') and bundle_import.title_key(meta['series']) not in bundle_import.bundle_keys(preferred):return None
        if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=n:return None
        if meta.get('year') and str(meta['year'])!=y:return None
        if reviewed_date and meta.get('month') and str(meta['month']).zfill(2)!=str(printed)[5:7]:return None
        if meta.get('publisher') and comicvine.publisher(meta['publisher'])!=comicvine.publisher(route['publisher']):return None
        with gcd_local.conn() as c:
            row=c.execute('SELECT s.name,s.publisher,s.year,i.number,i.key_date,i.on_sale_date FROM series s JOIN issue i ON i.series_id=s.id WHERE i.id=? AND s.id=?',(int(r['issue_id']),int(r['series_id']))).fetchall()
        if len(row)!=1:return None
        q=row[0]
        if (bundle_import.title_key(q['name']) not in bundle_import.bundle_keys(preferred) or comicvine.publisher(q['publisher'])!=comicvine.publisher(route['publisher'])
            or q['year']!=preferred['year'] or comicvine.number(q['number'])!=n):return None
        if reviewed_date:
            if (str(q['key_date'] or ''),str(q['on_sale_date'] or ''))!=(str(r['catalog_key_date'] or ''),str(r['catalog_on_sale_date'] or '')):return None
        elif str(q['key_date'])[:4]!=y:return None
        return {'publisher':route['publisher'],'series':route['series'],'number':n,'year':y,'verified_bundle_titles':sorted(bundle_import.bundle_keys(preferred))}
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):return None

def bundle_retry_signature(plan):
    if not plan:return ''
    return hashlib.sha256(json.dumps([BUNDLE_FILING_REV,plan['value']['id'],plan['spec']],sort_keys=True).encode()).hexdigest()
def saved_bundle_item(target):
    # The queued target contains the original verified listing identity. Allow
    # local recovery after the temporary search index has expired, without
    # fetching any external listing or changing the registered destination.
    page=target.get('release_page','')
    if not getcomics.safe_page(page):return None
    item=source_releases.lookup_item(page)
    if item:return item if item.get('kind')=='bundle' and safe_release_name(item['title'])==target.get('series') else None
    title=target.get('series','')
    if not title or safe_release_name(title)!=title:return None
    candidate={'kind':'bundle','title':title,'publisher':target.get('publisher',''),'page':page}
    return candidate if source_releases.bundle_range(candidate) else None

def held_bundle_step():
    # Retry only existing local archives. No source request or new transfer.
    if downloads.queue_usage()['used']:return False
    now=int(time.time())
    for job in downloads.list_jobs():
        target=job.get('target') or {}
        if job.get('status')!='complete' or job.get('filed') or target.get('kind')!='bundle' or (job.get('bundle_retry_revision')==BUNDLE_FILING_REV and job.get('bundle_retry_at',0)>now):continue
        src=downloads.OUT/job['filename']
        if not src.is_file() or src.is_symlink():continue
        item=saved_bundle_item(target)
        if not item:continue
        plan=bundle_download_plan({**item,'publisher':target.get('publisher')})
        signature=bundle_retry_signature(plan)
        errors=' '.join([str(job.get('error') or '')]+[str(i.get('reason') or '') for i in (job.get('bundle_result') or {}).get('items',[])])
        transient=any(t in errors.casefold() for t in ('index is busy','temporarily','could not verify or index','interrupted by restart'))
        attempts=int(job.get('bundle_retry_count') or 0)
        retry=bool(signature and (signature!=job.get('bundle_retry_signature') or (transient and attempts<3)))
        with downloads.LOCK:
            current=downloads.JOBS.get(job['id'])
            if not current or current.get('status')!='complete' or current.get('filed'):continue
            current.update(bundle_retry_at=now+300,bundle_retry_revision=BUNDLE_FILING_REV)
            if retry:current.update(bundle_retry_signature=signature,bundle_retry_count=attempts+1)
            downloads.persist()
        if retry:
            downloads.retry_filing(job['id'])
            return True
    return False
SINGLE_FILING_REV=4
def held_publisher_alias_match(meta,target):
    # Corporate publisher aliases are not permission to ignore any identity check.
    if not meta.get("publisher") or not target.get("publisher"):return False
    if comicvine.publisher(meta["publisher"])!=comicvine.publisher(target["publisher"]):return False
    if comicvine.publisher(target["publisher"])!="boomstudios":return False
    return bool(meta.get("series") and target.get("series") and str(meta.get("year") or "")==str(target.get("year") or "") and meta.get("year") and comicvine.number(meta.get("issue_number"))==comicvine.number(target.get("number")) and comicvine.number(target.get("number")) and filing_series_equivalent(comicvine.clean_series(meta["series"])[0],comicvine.clean_series(target["series"])[0]))
def held_single_step():
    # Existing successful transfers are eligible for a local retry only when
    # the improved parser can independently verify their exact issue identity.
    if downloads.queue_usage()['used']:return False
    for job in downloads.list_jobs():
        t=job.get('target') or {}
        if job.get('status')!='complete' or job.get('filed') or t.get('kind') in ('bundle','collection') or job.get('single_filing_revision')==SINGLE_FILING_REV or not comicvine.number(t.get('number')) :continue
        error=str(job.get('error'))
        if 'Embedded series does not match' not in error and 'Embedded publisher does not match' not in error:continue
        src=downloads.OUT/job['filename']
        if src.is_symlink() or not src.is_file() or src.resolve().parent!=downloads.OUT.resolve():continue
        st=src.stat();meta=embedded_metadata(str(src),st.st_mtime_ns,st.st_size)
        if 'Embedded publisher does not match' in error:
            if not held_publisher_alias_match(meta,t):continue
        elif not issue_labeled_series_match(meta,t) and not single_alias_target(meta,t):continue
        with downloads.LOCK:
            current=downloads.JOBS.get(job['id'])
            if not current or current.get('status')!='complete' or current.get('filed'):continue
            current['single_filing_revision']=SINGLE_FILING_REV;downloads.persist()
        downloads.retry_filing(job['id'])
        return True
    return False

def held_bundle_loop():
    while True:
        try:worked=held_bundle_step() or held_single_step()
        except Exception:logging.exception('Local held bundle recovery deferred');worked=False
        time.sleep(1 if worked else 30)

def catalog_extra_edition(meta,name,preferred):
    # A treasury edition or annual is not a duplicate of the numbered
    # run. Route it separately only if a unique closed catalog one-shot
    # has the exact derived title, publisher and date.
    if not preferred or preferred.get('source_only'):return None
    stem=pathlib.PurePosixPath(name).stem
    treasury=re.fullmatch(r'(.+?)\s+Treasury Edition\s*\(([^()]+?)\s+((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',stem,re.I)
    annual=re.fullmatch(r'(.+?)\s+v(?:ol(?:ume)?\.?)?\s*0*1\s+Annual\s+0*1\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',stem,re.I)
    if not treasury and not annual:return None
    base=(treasury or annual)[1];year=(treasury[3] if treasury else annual[2])
    if bundle_import.title_key(base) not in bundle_import.bundle_keys(preferred) or not preferred['year']<=int(year)<=preferred['end_year']:return None
    pub=preferred['publisher']
    if treasury and not bundle_import.same_scan_publisher(treasury[2],pub):return None
    full=base+(' Treasury Edition' if treasury else ' Annual')
    if meta.get('series') and bundle_import.title_key(meta['series'])!=bundle_import.title_key(full):return None
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!='1':return None
    if meta.get('publisher') and comicvine.publisher(meta['publisher'])!=comicvine.publisher(pub):return None
    if meta.get('year') and str(meta['year'])!=year:return None
    try:
        with gcd_local.conn() as c:
            if annual:
                earliest=c.execute('SELECT MIN(year) FROM series WHERE normalized=? AND publisher_key=? AND year_uncertain=0',(comicvine.norm(base),gcd_local.publisher(pub))).fetchone()[0]
                if earliest!=preferred['year']:return None
            rows=c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year=? AND year_uncertain=0 AND current=0 AND issue_count=1',(comicvine.norm(full),gcd_local.publisher(pub),int(year))).fetchall()
            if len(rows)!=1:return None
            v=rows[0];issues=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()
            if len(issues)!=1:return None
            i=issues[0]
            if comicvine.number(i['number'])!='1' and not (annual and i['number']=='[nn]'):return None
            if year not in {str(i[k] or '')[:4] for k in ('key_date','on_sale_date')}:return None
            return dict(v),year
    except (sqlite3.Error,OSError,ValueError,TypeError):return None

def catalog_titled_bonus(meta,name,preferred):
    """Resolve an independently numbered anthology bonus to its own catalog series."""
    if not preferred or not preferred.get('source_verified'):return None
    m=re.fullmatch(r'(.+?)\s+#?0*(\d+)\s*\(([^()]+)\)\s*\(((?:18|19|20)\d{2})\)\s*\(([^()]+)\)(?:\s*\((?:c2c|ctc|scan)\))?',pathlib.PurePosixPath(name).stem,re.I)
    if not m or bundle_import.title_key(m[1]) in bundle_import.bundle_keys(preferred) or bundle_import.title_key(m[3]) not in bundle_import.bundle_keys(preferred):return None
    number=comicvine.number(m[2]);year=m[4];pub=preferred['publisher']
    if not bundle_import.same_scan_publisher(m[5],pub) or not preferred['year']-5<=int(year)<=preferred['end_year']:return None
    if meta.get('series') and bundle_import.title_key(meta['series'])!=bundle_import.title_key(m[1]):return None
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=number:return None
    if meta.get('publisher') and not bundle_import.same_scan_publisher(meta['publisher'],pub):return None
    if meta.get('year') and str(meta['year'])!=year:return None
    matches=[]
    try:
        with gcd_local.conn() as c:
            for v in c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year_uncertain=0 AND year<=?',(comicvine.norm(m[1]),gcd_local.publisher(pub),int(year))):
                rows=c.execute('SELECT number,title,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()
                for i,n,_ in gcd_local.catalog_number_rows(rows):
                    if n==number and bundle_import.title_key(i['title'])==bundle_import.title_key(m[3]) and year in {str(i[k] or '')[:4] for k in ('key_date','on_sale_date')}:
                        matches.append((dict(v),number,year))
    except (sqlite3.Error,OSError,ValueError,TypeError):return None
    return matches[0] if len(matches)==1 else None

def catalog_fractional_bonus(meta,name,preferred):
    # An explicit fractional issue may be omitted from a source's integer
    # range. Route it only to an independently verified exact catalog volume,
    # never assume a cover/preview is a numbered issue.
    if not preferred or preferred.get('source_only'):return None
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+\.5|1/2|½)\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',pathlib.PurePosixPath(name).stem,re.I)
    if not m:return None
    n=comicvine.number(m[2]);year=m[3];keys=bundle_import.bundle_keys(preferred)
    if n in preferred['numbers'] or bundle_import.title_key(m[1]) not in keys or not preferred['year']<=int(year)<=preferred['end_year']:return None
    if meta.get('series') and bundle_import.title_key(meta['series']) not in keys:return None
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=n:return None
    if meta.get('publisher') and comicvine.publisher(meta['publisher'])!=comicvine.publisher(preferred['publisher']):return None
    if meta.get('year') and str(meta['year'])!=year:return None
    seg=set((preferred.get('issue_segments') or {}).values())
    if len(seg)!=1:return None
    seg=next(iter(seg))
    if not isinstance(seg,str) or not re.fullmatch(r'gcd:\d+',seg):return None
    try:
        with gcd_local.conn() as c:
            v=c.execute('SELECT * FROM series WHERE id=? AND publisher_key=? AND year=? AND year_uncertain=0',(int(seg[4:]),gcd_local.publisher(preferred['publisher']),preferred['year'])).fetchone()
            if not v or bundle_import.title_key(v['name']) not in keys:return None
            rows=[i for i,num,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()) if num==n and year in {str(i[k] or '')[:4] for k in ('key_date','on_sale_date')}]
            if len(rows)!=1:return None
    except (sqlite3.Error,OSError,ValueError,TypeError):return None
    return {'publisher':preferred['publisher'],'series':preferred['series'],'number':n,'year':year,'verified_bundle_titles':sorted(keys)}

def catalog_special_bonus(meta,name,preferred):
    if not preferred or preferred.get('source_only'):return None
    m=re.fullmatch(r'(.+? Christmas Special)\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^()]*\))*',pathlib.PurePosixPath(name).stem,re.I)
    if not m or not meta.get('series') or bundle_import.title_key(meta['series'])!=bundle_import.title_key(m[1]) or comicvine.number(meta.get('issue_number'))!='1' or comicvine.publisher(meta.get('publisher'))!=comicvine.publisher(preferred['publisher']):return None
    base=comicvine.clean_series(preferred['canonical_title'])[0]
    if not m[1].casefold().startswith(base.casefold()+' ') or not preferred['year']<=int(m[2])<=preferred['end_year']+1:return None
    try:
        with gcd_local.conn() as c:
            rows=c.execute('SELECT * FROM series WHERE normalized=? AND publisher_key=? AND year_uncertain=0 AND current=0 AND issue_count=1',(comicvine.norm(m[1]),gcd_local.publisher(preferred['publisher']))).fetchall()
            if len(rows)!=1:return None
            v=rows[0];issues=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()
            if len(issues)!=1:return None
            i=issues[0];dates={str(i[k] or '')[:4] for k in ('key_date','on_sale_date')}
            if comicvine.number(i['number'])!='1' or m[2] not in dates or str(meta.get('year') or '') not in dates:return None
            return dict(v),m[2]
    except (OSError,ValueError,TypeError,sqlite3.Error):return None

def bundle_bonus_target(meta,name,preferred):
    fractional=catalog_fractional_bonus(meta,name,preferred)
    if fractional:return fractional
    titled=catalog_titled_bonus(meta,name,preferred)
    if titled:
        v,number,year=titled
        value={'id':'gcd:'+str(v['id']),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'release':'','cover':'','count':v['issue_count'],'volume':None}
        folder=register_new_series(value['id'],verified=value,followed=False)
        return {'publisher':folder['publisher'],'series':folder['series'],'number':number,'year':year,'verified_bundle_titles':[bundle_import.title_key(v['name'])]}
    extra=catalog_extra_edition(meta,name,preferred) or catalog_special_bonus(meta,name,preferred)
    if extra:
        v,year=extra
        value={'id':'gcd:'+str(v['id']),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'release':'','cover':'','count':1,'volume':None}
        folder=register_new_series(value['id'],verified=value,followed=False)
        return {'publisher':folder['publisher'],'series':folder['series'],'number':'1','year':year,'verified_bundle_titles':[bundle_import.title_key(v['name'])]}
    # Explicitly branded bonus issues may belong to their own one-shot,
    # rather than the advertised numbered run. Accept only a unique exact
    # GCD edition, independently matching title, brand, issue and date.
    if not preferred or preferred.get('source_only'):return None
    stem=pathlib.PurePosixPath(name).stem
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?(0\.5|1/2|½)\s*(?:\(((?:18|19|20)\d{2})\)\s*)?\(Wizard\)(?:\s*\([^)]*\))*',stem,re.I)
    if not m:return None
    number=comicvine.number(m[2]);base=comicvine.clean_series(m[1])[0]
    if number in preferred['numbers'] or bundle_import.title_key(base) not in {bundle_import.title_key(preferred.get(k)) for k in ('title','canonical_title','series')}:return None
    key=comicvine.norm('Wizard Presents: '+base)
    if meta.get('series') and comicvine.norm(comicvine.clean_series(meta['series'])[0]) not in (key,comicvine.norm(base)):return None
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=number:return None
    matches=[]
    try:
        with gcd_local.conn() as c:
            for v in c.execute('SELECT * FROM series WHERE normalized=? AND year BETWEEN ? AND ? AND year_uncertain=0 AND current=0 AND issue_count=1',(key,preferred['year'],preferred['end_year'])):
                pub_parts={gcd_local.publisher(p.strip()) for p in v['publisher'].split(';')}
                if pub_parts!={gcd_local.publisher(preferred['publisher']),'wizard'}:continue
                if meta.get('publisher') and gcd_local.publisher(meta['publisher']) not in pub_parts|{gcd_local.publisher(v['publisher'])}:continue
                for issue,n,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall()):
                    year=str(issue['on_sale_date'] or issue['key_date'] or '')[:4]
                    if n==number and year.isdigit() and preferred['year']<=int(year)<=preferred['end_year'] and (not m[3] or m[3]==year) and (not meta.get('year') or str(meta['year'])==year):
                        matches.append((dict(v),year))
    except (sqlite3.Error,OSError,ValueError,TypeError):return None
    if len(matches)!=1:return None
    v,year=matches[0]
    value={'id':'gcd:'+str(v['id']),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'release':'','cover':'','count':1,'volume':None}
    folder=register_new_series(value['id'],verified=value,followed=False)
    return {'publisher':folder['publisher'],'series':folder['series'],'number':number,'year':year,'verified_bundle_titles':[bundle_import.title_key(base),bundle_import.title_key(v['name'])]}

def remove_verified_wrong_route_duplicates(old,run):
    if not old:return 0
    source_correction=old.get('source_only') and old.get('source_verified') and run.get('source_verified') and old.get('source_page')==run.get('source_page')
    printed_correction=(run.get('corrected_original_publisher') and comicvine.publisher(old.get('publisher'))=='crossgen' and comicvine.publisher(run.get('publisher'))=='archangelstudios' and bundle_import.title_key(old.get('title'))=='theredstarswordoflies' and old.get('year')==2006 and set(old.get('numbers',[]))==set(run.get('numbers',[]))=={'1','2','3'})
    year_correction=source_correction and run.get('corrected_source_start_year') and old.get('year')==run.get('year',0)+1 and set(old.get('numbers',[]))==set(run.get('numbers',[]))
    if not (source_correction or printed_correction) or (old.get('year')!=run.get('year') and not year_correction) or bundle_import.title_key(old.get('title'))!=bundle_import.title_key(run.get('title')):return 0
    if (old.get('publisher'),old.get('series'))==(run.get('publisher'),run.get('series')):return 0
    removed=0
    with db() as c:
        rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(old['publisher'],old['series']))]
        for r in rows:
            ident=comicvine.identity(r,{})
            n=ident[3] if ident else None
            route=(run.get('issue_targets') or {}).get(n)
            if not route or n not in old['numbers']:continue
            source=ROOT/r['rel']
            if source.is_symlink() or not source.is_file() or source.resolve()!=source or ROOT not in source.parents:continue
            candidates=[dict(x) for x in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(route['publisher'],route['series'])) if (i:=comicvine.identity(dict(x),{})) and i[3]==n]
            if len(candidates)!=1:continue
            dest=ROOT/candidates[0]['rel']
            if dest==source or dest.is_symlink() or not dest.is_file() or dest.resolve()!=dest or ROOT not in dest.parents:continue
            st=source.stat();dt=dest.stat()
            if st.st_size!=dt.st_size or digest_file(source)!=digest_file(dest):continue
            if source.stat().st_mtime_ns!=st.st_mtime_ns or dest.stat().st_mtime_ns!=dt.st_mtime_ns:continue
            source.unlink();removed+=1
    if removed:make_index()
    return removed

def file_download_result(src,target):
    kind=target.get('kind')
    if kind=='collection':return file_collection(src,target)
    if kind=='bundle':
        if src.is_symlink() or not src.is_file() or src.resolve().parent!=downloads.OUT.resolve():raise ValueError('Bundle staging file unavailable')
        item=saved_bundle_item(target)
        plan=None
        if item:
            plan=bundle_download_plan({**item,'publisher':target.get('publisher')})
            old=target.get('bundle_run')
            if plan is not None and (not old or (plan['folder'] and (old['publisher'],old['series'])==(plan['folder']['publisher'],plan['folder']['series'])) or plan.get('corrected_source_record')==old or (plan['spec'].get('corrected_original_publisher') and comicvine.publisher(old.get('publisher'))=='crossgen' and bundle_import.title_key(old.get('series'))=='theredstarswordoflies' and old.get('year')==2006 and set(old.get('numbers',[]))=={'1','2','3'})):
                run=materialize_bundle_plan(plan)
                target={**target,'publisher':run['publisher'],'bundle_run':run}
                if plan.get('corrected_source_record'):target['prior_source_run']=plan['corrected_source_record']
                source_releases.register(item['page'],run['publisher'],run['series'])
        with zipfile.ZipFile(src) as z:result=bundle_import.import_zip(z,downloads.OUT,db,embedded_metadata,file_into_series,lambda p:render(p,0,True),preferred=target.get('bundle_run'),quality=bundle_copy_quality,bonus_resolver=bundle_bonus_target,duplicate_compare=bundle_same_issue_images,identity_resolver=verified_archive_identity)
        counts=result['counts'];held=counts.get('unmatched',0)+counts.get('invalid',0);name=src.name
        verified_target=target.get('bundle_run')
        if verified_target and counts.get('imported'):
            enqueue_page_lookup(verified_target['publisher'],verified_target['series'],priority=2)
        if not held:
            if target.get('prior_source_run'):remove_verified_wrong_route_duplicates(target['prior_source_run'],verified_target)
            elif plan and plan.get('corrected_source_record'):remove_verified_wrong_route_duplicates(plan['corrected_source_record'],verified_target)
            elif plan and plan['spec'].get('corrected_original_publisher') and old:remove_verified_wrong_route_duplicates(old,verified_target)
            src.unlink()
        reason=next((i['reason'] for i in result['items'] if i['status'] in ('unmatched','invalid')),'Could not verify issue')
        return {'filed':not held,'filename':name,'location':str(src) if held else None,'error':f'{held} unfiled: {reason}; original bundle retained' if held else None,'bundle_result':{'counts':counts,'items':result['items'][:100],**({'missing_expected':result['missing_expected']} if result.get('missing_expected') else {})},'target':target,'bundle_retry_signature':bundle_retry_signature(plan),'bundle_retry_revision':BUNDLE_FILING_REV,'bundle_retry_at':int(time.time())+300 if held else 0}
    # Use the same catalog-backed alias rule for incoming singles and
    # automatic retries. Recording the corrected target happens only after
    # the normal duplicate-safe transaction has successfully filed the file.
    if not src.is_symlink() and src.is_file() and src.resolve().parent==downloads.OUT.resolve() and single_alias_catalog(target.get('publisher'),target.get('series'),target.get('number'),target.get('year')):
        st=src.stat();meta=embedded_metadata(str(src),st.st_mtime_ns,st.st_size)
        corrected=single_alias_target(meta,target)
        if corrected:
            dest=file_into_series(src,corrected)
            old=(target['publisher'],target['series']);new=(corrected['publisher'],corrected['series'])
            if old!=new:
                try:
                    check=new_series.source_check(*old,target['number']) or {}
                    page=target.get('release_page') or check.get('page')
                    regs=source_releases.registrations()
                    if page and tuple(regs.get(page) or ())==old:
                        item=source_releases.lookup_item(page)
                        if item and comicvine.number(item.get('number'))==target['number'] and str(item.get('year'))==str(target['year']) and single_alias_catalog(old[0],item.get('title'),target['number'],target['year']):
                            source_releases.register(page,*new)
                            if old not in map(tuple,source_releases.registrations().values()) and not new_series.tracked_entry(*old):
                                if INDEX_LOCK.acquire(timeout=5):
                                    try:
                                        with sqlite3.connect(DB,timeout=5) as c:c.execute('DELETE FROM series_stats WHERE publisher=? AND series=? AND file_count=0 AND NOT EXISTS(SELECT 1 FROM comics WHERE publisher=? AND series=?)',(*old,*old))
                                    finally:INDEX_LOCK.release()
                except Exception:logging.warning('Verified single issue filed; placeholder registration cleanup deferred')
            return dict(filed=True,filename=dest.name,location=str(dest),error=None,target=corrected)
    return file_into_series(src,target)

downloads.FILE_HANDLER=file_download_result
nzb.FILE_HANDLER=file_into_series
if os.environ.get("COMICS_MANUAL_ONLY",os.environ.get("COMICS_TEST_MANUAL_ONLY"))=="1":downloads.INBOX_COMPLETE_HANDLER=INDEX_WAKE.set

def missing_context(pub,series,num,origin='manual'):
    if not pub or not series or not comicvine.number(num):raise ValueError('Select a numbered issue')
    tracked=new_series.tracked_entry(pub,series)
    if origin.startswith('catalog-add:'):
        tail=origin.split(':',1)[1]
        value=existing_catalog_value(pub,series,int(tail)) if tail.isdigit() else None
        if not value:return None,None,{'state':'unmatched','message':'Existing series identity no longer verified.'}
        with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
        if len(rows)>10000:return None,None,{'state':'temporary','message':'Series coverage requires review.'}
        gaps=gcd_local.registered_gaps(value,rows)
        if not actionable_add_gaps(value,gaps):return None,None,{'state':'temporary','message':'Verified missing issue metadata unavailable.'}
        issue=next((i for i in gaps['missing'] if i['number']==num and released_issue(i)),None)
        if not issue:return None,None,{'state':'unmatched','message':'Issue is no longer a verified missing issue.'}
        return gaps,issue,None
    if origin=='automatic' and not new_series.is_followed(pub,series):return None,None,{'state':'unmatched','message':'Series unfollowed'}
    if origin=='automatic' and tracked and not tracked['backfill']:
        gaps=follow_recent_gaps(tracked)
    else:
        with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
        if len(rows)>10000:raise ValueError('Series too large')
        if origin=='automatic' and tracked and tracked['backfill'] and tracked['value'].get('backfill_known_on_add'):
            gaps=known_add_gaps(pub,series,tracked['value'],rows)
            if not actionable_add_gaps(tracked['value'],gaps):return None,None,{'state':'temporary','message':'Verified missing issue metadata unavailable.'}
        else:gaps=series_gap_result(pub,series,rows)
    if gaps.get('state')!='matched':return None,None,{'state':'temporary' if gaps.get('state') in ('temporary','checking') else 'unmatched','message':'Issue metadata is not yet available.' if gaps.get('state') in ('temporary','checking') else 'No verified Comic Vine volume match.'}
    issue=next((i for i in gaps['missing'] if i['number']==num),None)
    if not issue:return None,None,{'state':'unmatched','message':'Issue is not a verified missing issue.'}
    return gaps,issue,None
def source_page_hint(pub,series,num,year):
    if not year or not comicvine.number(num):return None
    previous=new_series.source_check(pub,series,num)
    if previous and previous.get('page') and getcomics.safe_page(previous['page']):
        # Prior exact match beats any inferred route.
        if previous['page'].rstrip('/').endswith('-'+str(year)):return previous['page']
    # Match the established series-specific slug, never invent a new title or
    # guess a publisher. Require at least two previous exact accepted listings.
    if comicvine.publisher(pub) not in ('marvel','dccomics'):return None
    prefixes={}
    for old in new_series.source_checks(pub,series):
        url=old.get('page');n=old.get('number')
        if old['state']!='matched' or not url or not n or not getcomics.safe_page(url):continue
        m=re.fullmatch(r'(https://getcomics\.org/(?:marvel|dc)/[a-z0-9%-]+)-'+re.escape(n)+r'-((?:18|19|20)\d{2})/?',url)
        if m:prefixes.setdefault(m[1],set()).add(n)
    reliable=[p for p,nums in prefixes.items() if len(nums)>=2]
    if len(reliable)==1:
        url=reliable[0]+'-'+num+'-'+str(year)+'/'
        if getcomics.safe_page(url):return url
    return None

def source_issue(pub,series,num,origin='manual'):
    gaps,issue,error=missing_context(pub,series,num,origin)
    if error:return error,None
    year=str(issue.get('release_year') or issue.get('store_date') or issue.get('date') or '')[:4]
    if not re.fullmatch(r'(?:18|19|20)\d{2}',year):year=None
    start_year=str(gaps.get('year') or '')
    if not re.fullmatch(r'(?:18|19|20)\d{2}',start_year):start_year=None
    result=getcomics.lookup(gaps['volume'],num,year,pub,start_year=start_year,page_hint=issue.get('source_page') or source_page_hint(pub,series,num,year))
    cover_year=str(issue.get('date') or '')[:4]
    if result['state']=='unmatched' and re.fullmatch(r'(?:18|19|20)\d{2}',cover_year) and cover_year!=year:
        result=getcomics.lookup(gaps['volume'],num,cover_year,pub,start_year=start_year,page_hint=source_page_hint(pub,series,num,cover_year))
    year=year or result.get('year')
    name=(gaps['volume']+' Issue '+num.zfill(3)+(' ('+year+')' if year else '')+'.cbz').replace('/','_').replace(chr(92),'_')
    return result,name

def check_issue_source(pub,series,num,origin='manual'):
    with SOURCE_QUEUE_LOCK:
        result,name=source_issue(pub,series,num,origin)
        if result['state']=='temporary' and getcomics.pause_until()>time.time():
            result['message']=getcomics.pause_message()
            if origin=='manual':
                new_series.bulk_add(pub,series,[num],origin='lookup');BULK_WAKE.set()
        return new_series.save_source_check(pub,series,num,result,name)
def queue_issue(pub,series,num,origin='manual'):
    with SOURCE_QUEUE_LOCK:
        if downloads.queue_paused():
            new_series.bulk_add(pub,series,[num],origin=origin);BULK_WAKE.set()
            return {'state':'queued','queued':True,'message':'Download queue paused. Resume to continue.'},202
        prior=new_series.source_check(pub,series,num)
        if prior and prior['state']=='matched' and prior['direct'] and prior['filename'] and getcomics.safe_dl(prior['direct']) and time.time()-prior['checked_at']<7*86400:
            gaps,issue,error=missing_context(pub,series,num,origin)
            result=error or {'state':'matched','direct':prior['direct'],'page':prior['page']}
            name=prior['filename']
        else:
            result,name=source_issue(pub,series,num,origin)
            new_series.save_source_check(pub,series,num,result,name)
        target={'publisher':pub,'series':series,'number':num}
        if result['state']=='temporary' and getcomics.pause_until()>time.time():
            new_series.bulk_add(pub,series,[num],origin=origin);BULK_WAKE.set()
            return {'state':'temporary','queued':True,'message':getcomics.pause_message()},202
        if result['state']!='matched':
            job=downloads.lookup_failure(name or f'{series} #{num}',target,result['state'],result.get('message','Direct source unavailable'),origin)
            return {'state':result['state'],'message':job['error'],'job':job},200
        target['year']=name.rsplit('(',1)[-1][:4]
        try:return downloads.enqueue(result['direct'],name,auto_format=True,target=target,origin=origin),201
        except ValueError as exc:
            if str(exc)!='Download queue is full':raise
            # Preserve manual intent in the existing durable queue; do not change concurrency.
            new_series.bulk_add(pub,series,[num],origin=origin);BULK_WAKE.set()
            return {'state':'queued','queued':True,'message':'Waiting for space in the transfer queue.'},202
def auto_issue_due(pub,series,num,now):
    check=new_series.source_check(pub,series,num)
    if check and check['state']!='matched':return False
    jobs=[j for j in downloads.list_jobs() if (j.get('target') or {}).get('publisher')==pub and (j.get('target') or {}).get('series')==series and (j.get('target') or {}).get('number')==num]
    # A previously checked failure remains visible; only an explicit retry
    # may re-attempt it. Never automatically repeat canceled/held/completed jobs.
    return not jobs
def known_add_gaps(pub,series,value,rows):
    if value.get('gcd_id') and gcd_local.ready():
        return gcd_local.registered_gaps(value,rows,gcd_provider.get_cache('gcd-series-recent:'+str(value['gcd_id'])))
    return series_gap_result(pub,series,rows,cached_only=True)

def actionable_add_gaps(value,result):
    if result.get('state')!='matched' or result.get('unknown_local'):return False
    return not result.get('unknown_catalog') or bool(value.get('gcd_id') and result.get('provider')==gcd_local.SOURCE)

def queue_verified_add_backfill(pub,series,value):
    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
    if len(rows)>10000:return 0
    gaps=known_add_gaps(pub,series,value,rows)
    if not actionable_add_gaps(value,gaps):return 0
    now=int(time.time())
    due=[i['number'] for i in gaps['missing'] if released_issue(i) and auto_issue_due(pub,series,i['number'],now)]
    if not new_series.is_followed(pub,series):return 0
    count=new_series.bulk_add(pub,series,due,origin='automatic')
    if count:BULK_WAKE.set()
    return count

def auto_download_pass():
    if downloads.queue_paused():return
    # Explicit follows only; use a bounded daily metadata window for large ongoing runs.
    now=int(time.time())
    candidates=new_series.auto_candidates(now)
    # Same-date followed volumes can share one recent issue lookup. The
    # existing 58-call cutoff and provider cooldown still apply.
    if candidates and cv_available(58) and not downloads.queue_paused():
        try:comicvine.prefetch_recent_follow_batch(candidates)
        except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):pass
    for item in candidates:
        if downloads.queue_paused():return
        pub,series=item['publisher'],item['series'];vid=item['id']
        with comicvine.connection() as c:used=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
        if used>=58 and not item['value'].get('gcd_id'):continue
        if item['backfill'] and item['value'].get('backfill_known_on_add'):
            queue_verified_add_backfill(pub,series,item['value'])
            new_series.auto_next(vid,86400);continue
        if not item['backfill']:
            result=follow_recent_gaps(item)
        else:
            with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 2001',(pub,series))]
            if len(rows)>2000:result=follow_recent_gaps(item)
            else:result=series_gap_result(pub,series,rows)
        if result.get('state')!='matched' or result.get('unknown_local') or result.get('unknown_catalog'):
            new_series.auto_next(vid,86400);continue
        due=[i['number'] for i in result['missing'] if released_issue(i) and (item['backfill'] or str(i.get('store_date') or i.get('date'))>item['followed_on']) and auto_issue_due(pub,series,i['number'],now)]
        if due and new_series.is_followed(pub,series):
            new_series.bulk_add(pub,series,due,origin='automatic');BULK_WAKE.set()
        new_series.auto_next(vid,86400)
def auto_download_loop():
    while True:
        try:auto_download_pass()
        except Exception:logging.exception('Automatic new-series check deferred')
        AUTO_WAKE.wait(300);AUTO_WAKE.clear()

def same_target(job,pub,series,num=None):
    t=job.get('target') or {}
    return t.get('publisher')==pub and t.get('series')==series and (num is None or t.get('number')==num)
def released_issue(issue):
    date=str(issue.get('store_date') or issue.get('date') or '')
    return bool(re.fullmatch(r'(?:18|19|20)\d{2}-\d{2}-\d{2}',date) and date<=time.strftime('%Y-%m-%d'))
def queue_series_batch(pub,series,check_only=False):
    if not pub or not series:raise ValueError('Select a series')
    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
    if len(rows)>10000:raise ValueError('Series too large')
    r=series_gap_result(pub,series,rows)
    if r.get('state')!='matched':raise ValueError('Issue metadata is not available yet')
    jobs=downloads.list_jobs();checks={j['number']:j for j in new_series.source_checks(pub,series)}
    numbers=[]
    for i in r['missing']:
        num=i['number'];date=str(i.get('store_date') or i.get('date') or '')
        if date and date>time.strftime('%Y-%m-%d'):continue
        # Exclude any previously attempted transfer; explicit per-issue retry is available.
        history=[j for j in jobs if same_target(j,pub,series,num)]
        check=checks.get(num)
        if check_only and (check or history):continue
        if not check_only:
            if not check or check['state']!='matched':continue
            if any(j['status'] in ('queued','downloading','filing','paused','pausing','complete') for j in history):continue
            if history and max(j.get('finished') or j['created'] for j in history)>check['checked_at']:continue
        numbers.append(num)
    count=new_series.bulk_add(pub,series,numbers,origin='lookup' if check_only else 'batch')
    if count:BULK_WAKE.set()
    return {'queued':count,'remaining':len(r['missing']),'message':f'{count} issues queued for '+('search check' if check_only else 'download') if count else 'No additional issues to '+('check' if check_only else 'download')}
BULK_LOOKUP_DELAY=2.5
BULK_MUTATION_LOCK=threading.RLock()
def bulk_download_pass():
    with BULK_MUTATION_LOCK:return _bulk_download_pass()
def _bulk_download_pass():
    worked=False
    for pending in new_series.bulk_pending():
        if downloads.queue_paused():return worked
        pub,series,num=(pending[k] for k in ('publisher','series','number'))
        if sum(j['status'] in ('queued','downloading','filing','paused','pausing') for j in downloads.list_jobs())>=downloads.QUEUE_CAPACITY:return worked
        if getcomics.pause_until()>time.time():return worked
        if any(same_target(j,pub,series,num) and j['status'] in ('queued','downloading','filing','paused','pausing','complete') for j in downloads.list_jobs()):
            new_series.bulk_set(pub,series,num,'submitted');worked=True;continue
        new_series.bulk_set(pub,series,num,'checking')
        try:
            if pending['origin']=='lookup':
                try:
                    check_issue_source(pub,series,num,origin='lookup')
                finally:
                    # Pace Check All searches even if a lookup fails. The
                    # existing provider Retry-After guard remains authoritative.
                    time.sleep(BULK_LOOKUP_DELAY)
            else:
                result,status=queue_issue(pub,series,num,origin=pending['origin'])
                if status==202 and result.get('state')=='queued':
                    new_series.bulk_set(pub,series,num,'pending');return worked
            if getcomics.pause_until()>time.time():
                new_series.bulk_set(pub,series,num,'pending');return worked
            new_series.bulk_set(pub,series,num,'submitted');worked=True
        except ValueError as e:
            if any(same_target(j,pub,series,num) and j['status'] in ('queued','downloading','filing','paused','pausing','complete') for j in downloads.list_jobs()):
                new_series.bulk_set(pub,series,num,'submitted')
            else:new_series.bulk_set(pub,series,num,'failed',str(e)[:180])
        except (OSError,sqlite3.Error):
            new_series.bulk_set(pub,series,num,'pending');return worked
        except Exception:
            logging.exception('Bulk issue check failed');new_series.bulk_set(pub,series,num,'failed','Could not check this issue');worked=True
    return worked
def bulk_download_loop():
    new_series.bulk_resume()
    while True:
        worked=False
        try:worked=bulk_download_pass()
        except Exception:logging.exception('Bulk lookup deferred')
        if not worked:BULK_WAKE.wait(5)
        BULK_WAKE.clear()
def nzb_offline_publisher(item):
    # A release title and exact issue/year identify a GCD volume only if unique
    # across publishers. Do not assume a publisher for an unrelated title.
    if not gcd_local.ready():return None
    try:
        title=comicvine.clean_series(item['title'])[0]
        with gcd_local.conn() as c:
            keys=[x[0] for x in c.execute('SELECT DISTINCT publisher_key FROM series WHERE normalized=? AND year_uncertain=0 AND year<=?',(comicvine.norm(title),int(item['year'])))]
            match=gcd_local.release_match(title,item['number'],item['year'],keys,c)
        if match:return dict(publisher=match['publisher'],series=f"{match['title']} ({match['start_year']})",source='Grand Comics Database')
    except (ValueError,sqlite3.Error,OSError):pass
    return None

def nzb_resolve_publisher(ident):
    item=nzb.selected(ident)
    if item.get('publisher'):return dict(publisher=item['publisher'],series=item['title'],source='Release publisher')
    result=nzb_offline_publisher(item)
    if result:return result
    # Live Comic Vine only when a user opens an unresolved release; its normal
    # cache and provider rate limit remain in effect.
    if comicvine.KEY.is_file():
        try:
            v=resolve_release_volume(dict(item,tags=[],title=comicvine.clean_series(item['title'])[0]))
            return dict(publisher=v['publisher'],series=f"{v['title']} ({v['start_year']})",source='Comic Vine')
        except (ValueError,comicvine.Temporary,OSError,sqlite3.Error):pass
    return dict(publisher='',series=item['title'],source=None)

def nzb_search_results(term,offset=0,pub='',series='',number=''):
    result=nzb.search(term,offset)
    with db() as c:
        rows=[dict(r) for r in c.execute('SELECT publisher,series,start_year,cover_id FROM series_stats')]
    byname={}
    for row in rows:byname.setdefault(comicvine.norm(comicvine.clean_series(row['series'])[0]),[]).append(row)
    try:
        released={(comicvine.norm(comicvine.clean_series(i['title'])[0]),str(i['number']),str(i['year'])):i for i in source_feed()['items']}
    except Exception:released={}
    active=[j for j in downloads.list_jobs()+nzb.jobs() if j.get('status') in ('queued','downloading','filing','paused','pausing','complete') and (j.get('status')!='complete' or j.get('filed'))]
    # Read only series appearing on this page rather than rescanning the library.
    issue_cache={}
    def owned_numbers(p,s):
        key=(p,s)
        if key not in issue_cache:
            with db() as c:files=[dict(x) for x in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',key)]
            issue_cache[key]={comicvine.number(identity[3]) for f in files if (identity:=comicvine.identity(f,{}))}
        return issue_cache[key]
    exact=[]
    for item in result['items']:
        key=comicvine.norm(comicvine.clean_series(item['title'])[0])
        num=comicvine.number(item['number'])
        known=released.get((key,str(item['number']),str(item['year'])))
        if known and (not item.get('publisher') or comicvine.publisher(known['publisher'])==comicvine.publisher(item['publisher'])):
            if known.get('cover'):item['cover']=known['cover']
            if not item.get('publisher'):item['publisher']=known['publisher']
        if not item.get('publisher'):
            metadata=nzb_offline_publisher(item)
            if metadata:item.update(publisher=metadata['publisher'],suggested_series=metadata['series'])
        matches=byname.get(key,[])
        if item.get('publisher'):
            matches=[m for m in matches if comicvine.publisher(m['publisher'])==comicvine.publisher(item['publisher'])]
        if pub and series:
            if key!=comicvine.norm(comicvine.clean_series(series)[0]) or num!=comicvine.number(number):continue
            matches=[m for m in matches if m['publisher']==pub and m['series']==series]
            if not matches:continue
        candidates=[]
        for m in matches[:15]:
            owned=num in owned_numbers(m['publisher'],m['series'])
            waiting=any(same_target(j,m['publisher'],m['series'],num) and j['status']!='complete' for j in active)
            candidates.append(dict(m,owned=owned,queued=waiting))
        item['matches']=candidates
        # Ambiguous editions remain visible if any matching series is missing this issue.
        if matches and len(matches)<=15 and all(m['owned'] for m in candidates):
            item['library_status']='owned'
        elif matches and len(matches)<=15 and all(m['owned'] or m['queued'] for m in candidates):
            item['library_status']='queued'
        else:
            item['library_status']='available'
            # Newly submitted series may not have an index row until SAB completes.
            if not matches and item.get('publisher') and any(comicvine.norm(comicvine.clean_series((j.get('target') or {}).get('series',''))[0])==key and comicvine.publisher((j.get('target') or {}).get('publisher',''))==comicvine.publisher(item['publisher']) and comicvine.number((j.get('target') or {}).get('number'))==num and str((j.get('target') or {}).get('year'))==str(item['year']) and j['status']!='complete' for j in active):
                item['library_status']='queued'
        item['issue_key']=json.dumps([key,num,str(item['year']),comicvine.publisher(item.get('publisher',''))],separators=(',',':'))
        if not item.get('cover') and len(matches)==1 and matches[0]['cover_id']:item['cover']='/api/comics/'+matches[0]['cover_id']+'/cover'
        exact.append(item)
    result['items']=exact
    return result

def nzb_scan_page(pub,series,offset):
    title=comicvine.clean_series(series)[0];key=comicvine.norm(title)
    result=nzb.search(title,offset)
    items=[]
    for item in result['items']:
        if item.get('blocked') or comicvine.norm(comicvine.clean_series(item['title'])[0])!=key:continue
        if not item.get('publisher'):
            metadata=nzb_offline_publisher(item)
            if metadata:item['publisher']=metadata['publisher']
        if not item.get('publisher') or comicvine.publisher(item['publisher'])!=comicvine.publisher(pub):continue
        # Explicit volume labels may describe an entirely different run.
        v=re.search(r'\bvol(?:ume)?\.?\s*0*(\d+)\s*$',item['title'],re.I)
        s=re.search(r'\bvol(?:ume)?\.?\s*0*(\d+)\s*$',series,re.I)
        if v and (not s or s[1]!=v[1]):continue
        items.append(item)
    return {'items':items,'more':result['more']}

def nzb_auto_targets(pub,series,number=None,matched_only=False):
    # Automatic selection requires verified catalog metadata; cached-only avoids
    # creating another round of live Comic Vine lookups for each missing issue.
    if not pub or not series:raise ValueError('Select a library series.')
    with db() as c:
        rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
        known=bool(c.execute('SELECT 1 FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone())
        others=[dict(r) for r in c.execute('SELECT publisher,series FROM series_stats')]
    if not known:raise ValueError('Series is not in the library.')
    gaps=series_gap_result(pub,series,rows,cached_only=True)
    title=comicvine.clean_series(gaps.get('volume') or series)[0]
    key=comicvine.norm(title)
    ambiguous=sum(comicvine.norm(comicvine.clean_series(x['series'])[0])==key for x in others)>1
    checks={x['target']['number']:x for x in nzb_auto.checks(pub,series)}
    jobs=downloads.list_jobs()+nzb.jobs()
    result=[]
    owned={comicvine.number(ident[3]) for row in rows if (ident:=comicvine.identity(row,{}))}
    source_issues=nzb_auto.scan_info(pub,series).get('issues') or {}
    catalog={comicvine.number(i.get('number')):i for i in gaps.get('missing',[])} if gaps.get('state')=='matched' else {}
    for n,years in source_issues.items():
        if n not in catalog and n not in owned and len(years)==1:catalog[n]={'number':n,'release_year':years[0],'nzb_observed':True}
    for issue in catalog.values():
        num=comicvine.number(issue.get('number'))
        if not num or num in owned or number is not None and num!=comicvine.number(number):continue
        if matched_only and checks.get(num,{}).get('state')!='matched':continue
        if any(same_target(j,pub,series,num) and j['status'] in ('queued','downloading','filing','paused','pausing','complete') for j in jobs):continue
        date=str(issue.get('store_date') or issue.get('date') or '')[:10]
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',date) and date>time.strftime('%Y-%m-%d'):continue
        years=sorted({str(issue.get(k) or '')[:4] for k in ('release_year','store_date','date') if re.fullmatch(r'(?:18|19|20)\d{2}',str(issue.get(k) or '')[:4])})
        if not years:continue
        result.append(dict(publisher=pub,series=series,number=num,title=title,years=years,ambiguous=ambiguous))
    if number is not None and not result:raise ValueError('No verified missing, released issue with a known publication year.')
    return result

def nzb_auto_match(target,attempted):
    current=nzb_auto_targets(target['publisher'],target['series'],target['number'])[0]
    title=current['title'];num=current['number'];years=current['years']
    key=comicvine.norm(title)
    variants=list(dict.fromkeys([num.zfill(3),num.zfill(2),num]))
    valid={}
    source_volume=re.search(r'\bvol(?:ume)?\.?\s*0*(\d+)\s*$',current['series'],re.I)
    def examine(items):
        for item in items:
            if item['id'] in attempted or item.get('blocked') or nzb.blocked(item['id']):continue
            if comicvine.norm(comicvine.clean_series(item['title'])[0])!=key or comicvine.number(item['number'])!=num or str(item['year']) not in years:continue
            explicit=item.get('publisher')
            if explicit and comicvine.publisher(explicit)!=comicvine.publisher(current['publisher']):continue
            if not explicit and current['ambiguous']:continue
            volume=re.search(r'\bvol(?:ume)?\.?\s*0*(\d+)\s*$',item['title'],re.I)
            if volume and (not source_volume or volume[1]!=source_volume[1]):continue
            valid[item['id']]=item
    # Reuse recent scan/search matches, and stop as soon as an eligible candidate
    # exists. Search other number paddings only if that candidate fails later.
    examine(nzb.cached_results())
    if not valid:
        for variant in variants:
            examine(nzb.search(title+' '+variant)['items'])
            if valid:break
    return sorted(valid.values(),key=lambda x:(bool(x.get('publisher')),x.get('listed') or 0),reverse=True)

def nzb_auto_submit(target,ident,plan_id):
    return submit_nzb(dict(id=ident,publisher=target['publisher'],series=target['series']),plan_id)

def submit_nzb(d,auto_plan_id=None):
    item=nzb.selected(str(d.get('id',''))[:32])
    pub=str(d.get('publisher','')).strip();series=str(d.get('series','')).strip()
    if not pub or not series or any(len(x.encode('utf8'))>200 or x.startswith('.') or pathlib.Path(x).name!=x or '/' in x or chr(92) in x or any(ord(a)<32 for a in x) for x in (pub,series)):
        raise ValueError('Enter a valid publisher and series.')
    if comicvine.norm(comicvine.clean_series(series)[0])!=comicvine.norm(comicvine.clean_series(item['title'])[0]):
        raise ValueError('The selected series does not match the release title.')
    target=dict(publisher=pub,series=series,number=item['number'],year=item['year'],nzb_release_id=item['id'])
    with SOURCE_QUEUE_LOCK:
        with db() as c:rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
        if any((comicvine.identity(row,{}) or ('','','',''))[3]==item['number'] for row in rows):
            raise ValueError('This issue is already in your library.')
        if any(same_target(job,pub,series,item['number']) and job['status'] in ('queued','downloading','filing','paused','pausing','complete') for job in downloads.list_jobs()+nzb.jobs()):
            raise ValueError('This issue is already queued or filed.')
        folder=ROOT/pub/series
        if folder.resolve()!=folder or ROOT not in folder.parents:raise ValueError('Invalid library folder.')
        # A new library folder is created only for an explicitly selected release and confirmed publisher.
        folder.mkdir(parents=True,exist_ok=True)
        return nzb.submit(item['id'],target,auto_plan_id=auto_plan_id)

def download_status(pub=None,series=None):
    jobs=downloads.list_jobs()+nzb.jobs()+nzb_auto.virtual_jobs(pub,series)
    now=time.time();pause=getcomics.pause_until()
    if downloads.queue_paused():waiting_reason='Download queue paused. Resume to continue.'
    elif pause>now:waiting_reason=getcomics.pause_message()
    elif sum(j['status'] in ('queued','downloading','filing','paused','pausing') for j in jobs)>=downloads.QUEUE_CAPACITY:waiting_reason='Waiting for space in the transfer queue.'
    else:waiting_reason='Queued for GetComics source search.'
    if pub is not None and series is not None:jobs=[j for j in jobs if same_target(j,pub,series)]
    for item in new_series.bulk_status(pub,series):
        if item['origin']=='lookup' and pub is None:continue
        target={k:item[k] for k in ('publisher','series','number')}
        if any(same_target(j,*target.values()) and j['status'] in ('queued','downloading','filing','paused','pausing','complete') for j in jobs):continue
        state={'pending':'lookup_queued','checking':'finding','failed':'failed'}[item['status']]
        jobs.append({'id':'batch:'+hashlib.sha256(json.dumps(target).encode()).hexdigest()[:32],'filename':target['series']+' #'+target['number'],'target':target,'status':state,'origin':item['origin'],'received':0,'total':None,'created':item['requested'],'finished':None,'error':item['message'],'waiting_reason':waiting_reason if state=='lookup_queued' else None,'filed':False})
    return sorted(jobs,key=lambda j:j['created'],reverse=True)

def discover_transfer_status(page=None):
    latest={}
    for j in download_status():
        t=j.get('target') or {};release=t.get('release_page')
        if not release or (page and page!=release) or release in latest:continue
        target={k:t[k] for k in ('release_page','kind','publisher','series','number','year') if k in t}
        run=t.get('bundle_run')
        if isinstance(run,dict):target['bundle_run']={k:run[k] for k in ('publisher','series','numbers') if k in run}
        row={k:j[k] for k in ('id','status','received','total','filed','error','created','filename','collection_id') if k in j}
        row['target']=target
        if isinstance(j.get('bundle_result'),dict):row['bundle_result']={'counts':j['bundle_result'].get('counts') or {}}
        latest[release]=row
    return {'jobs':list(latest.values()),'dismissed_bundle_pages':sorted(set(dismissed_bundle_pages())|set(downloads.processed_bundle_pages())),'processed_bundle_pages':downloads.processed_bundle_pages(),'bundle_blocklist':downloads.blocked_bundle_pages()}

def large_scan_loop():
    while True:
        try:worked=comicvine.large_scan_step(gcd_provider.pending_ids())
        except Exception:
            logging.exception('Large series metadata page deferred');worked=False
        time.sleep(30 if worked else 60)

def gcd_scan_loop():
    while True:
        try:worked=gcd_provider.step()
        except Exception:logging.exception('GCD metadata page deferred');worked=False
        time.sleep(4 if worked else 60)

def following_summary():
    items=new_series.following()
    if not items:return items
    tracked={x['id']:x for x in new_series.tracked()}
    with db() as c:
        c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
        now=int(time.time())
        for item in items:
            pub,series=item['publisher'],item['series']
            row=c.execute("SELECT s.file_count,v.state,v.missing FROM series_stats s LEFT JOIN cov.coverage v ON v.publisher=s.publisher AND v.series=s.series AND v.signature=s.signature AND v.expires>? WHERE s.publisher=? AND s.series=?",(now,pub,series)).fetchone()
            if row and row['state'] in ('missing','complete'):
                item.update(missing=row['missing'],estimated=False);continue
            count=tracked[item['id']]['value'].get('count')
            if not isinstance(count,int) or count<=0:item.update(missing=None,estimated=True);continue
            files=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
            nums={ident[3] for r in files if (ident:=comicvine.identity(r,{}))}
            item.update(missing=max(0,count-len(nums)),estimated=True)
    return sorted(items,key=lambda x:(-(x['missing'] if x['missing'] is not None else -1),x['title'].casefold()))
# Page reads never wait on external metadata or the provider's network lock.
PAGE_LOOKUP_WAKE=threading.Event()
PAGE_LOOKUP_ACTIVE=None
def cv_retry_at(limit):
    now=int(time.time())
    with comicvine.connection() as c:
        calls=[r[0] for r in c.execute('SELECT at FROM calls WHERE at>=? ORDER BY at',(now-3600,))]
        pauses=[r[0] for r in c.execute("SELECT expires FROM cached WHERE kind='provider' AND key IN ('pause','auth-primary') AND expires>?",(now,))]
    allowance=calls[len(calls)-limit]+3601 if len(calls)>=limit else now
    return max([now,allowance,*pauses])

def cv_available(limit):
    return comicvine.KEY.is_file() and cv_retry_at(limit)<=int(time.time())
def enqueue_page_lookup(pub,series,priority=1):
    now=int(time.time());key=(pub,series)
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        old=c.execute('SELECT retry_after FROM page_lookup_retry WHERE publisher=? AND series=?',key).fetchone()
        next_at=max(now,old[0] if old else now)
        c.execute("""INSERT INTO page_lookup_queue VALUES (?,?,?,?,?)
          ON CONFLICT(publisher,series) DO UPDATE SET priority=max(page_lookup_queue.priority,excluded.priority)""",(*key,now,next_at,priority))
        actual=c.execute('SELECT requested,next_at FROM page_lookup_queue WHERE publisher=? AND series=?',key).fetchone()
    PAGE_LOOKUP_WAKE.set()
    return (int(actual[0]),int(actual[1]))
def prioritize_recent_metadata():
    now=int(time.time())
    with new_series.conn() as c:
        recent=c.execute('SELECT publisher,series FROM series_recent WHERE added_at>=?',(now-86400,)).fetchall()
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        c.executemany('UPDATE page_lookup_queue SET priority=max(priority,2),next_at=min(next_at,?) WHERE publisher=? AND series=?',[(now,pub,series) for pub,series in recent])

def canonical_volume(pub,series,tracked=None):
    if tracked and tracked.get('volume'):return comicvine.current_known_volume(tracked['volume'])
    bound=comicvine.bound_volume(pub,series)
    if bound:return bound
    title,year=(tracked['title'],tracked['start_year']) if tracked else comicvine.clean_series(series)
    vs=comicvine.volume_search(title,pub,cached_only=True) or []
    candidates=[v for v in vs if comicvine.publisher(v['publisher']['name'])==comicvine.publisher(pub) and (not year or str(v.get('start_year'))==str(year))]
    if len(candidates)==1:return candidates[0]
    if not candidates:return None
    with db() as c:rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
    return comicvine.resolve_owned_volume(rows,candidates,cached_only=True)

def local_coverage_sufficient(result):
    """Only authoritative, complete local issue metadata can skip enrichment."""
    return (
        result.get('state')=='matched'
        and result.get('provider') in (gcd_local.SOURCE,'Publisher catalog')
        and int(result.get('catalog_total') or 0)>0
        and not result.get('unknown_catalog')
        and not result.get('unknown_local')
    )

def prefetch_due_cv(due,limit):
    # Batch only known identities whose local authoritative catalog is not
    # sufficient. Explicit manual refresh remains ahead of background work.
    if len(due)<2 or not cv_available(limit):return set()
    candidates=[];seen=set()
    for item in due:
        if item.get('priority',0)>=3:continue
        pub,series=item['publisher'],item['series']
        v=canonical_volume(pub,series,new_series.tracking(pub,series))
        if not comicvine.batch_candidate(v) or v['id'] in seen:continue
        with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
        if len(rows)>10000:continue
        result=series_gap_result(pub,series,rows,cached_only=True)
        if local_coverage_sufficient(result):continue
        seen.add(v['id']);candidates.append(v)
        if len(candidates)>=100:break
    if len(candidates)<2:return set()
    try:
        with comicvine.background_requests():
            return comicvine.prefetch_known_catalogs(candidates,lambda:cv_available(limit))
    except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):return set()

def page_lookup_loop():
    global PAGE_LOOKUP_ACTIVE
    next_followed=0
    while True:
        try:
            now=int(time.time())
            if now>=next_followed and os.environ.get("COMICS_MANUAL_ONLY",os.environ.get("COMICS_TEST_MANUAL_ONLY"))!="1":
                for item in new_series.tracked():
                    if not new_series.is_followed(item['publisher'],item['series']):continue
                    v=item['value']['volume']
                    if not v:continue
                    vid=v['id']
                    if comicvine.cache_get('series-issues',str(vid)) is not None:continue
                    if gcd_provider.status(vid) is not None:continue
                    enqueue_page_lookup(item['publisher'],item['series'],priority=0)
                next_followed=now+300
            with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                c.row_factory=sqlite3.Row
                due=[dict(r) for r in c.execute('SELECT * FROM page_lookup_queue WHERE next_at<=? ORDER BY priority DESC,requested LIMIT 100',(now,))]
            if due and due[0]['priority']<3:
                prefetch_due_cv(due,comicvine.AUTO_LIBRARY_LIMIT)
            for item in due:
                pub,series=item['publisher'],item['series'];key=(pub,series)
                tracked=new_series.tracking(pub,series)
                v=canonical_volume(pub,series,tracked)
                # Refresh a previously scanned volume's missing synopsis only on an explicit request.
                # Retain cached issue metadata and the usual Comic Vine request budget.
                synopsis_pending=bool(v and item['priority']>=3 and not comicvine.volume_synopsis_known(comicvine.current_known_volume(v)))
                if synopsis_pending and cv_available(comicvine.HOUR_LIMIT):
                    try:
                        with comicvine.background_requests(False):
                            refreshed=comicvine.refresh_known_volumes([v],require_synopsis=True)
                        if refreshed:
                            v=refreshed[0];synopsis_pending=not comicvine.volume_synopsis_known(v)
                    except (comicvine.Temporary,OSError,sqlite3.Error,ValueError,KeyError,TypeError):pass
                if synopsis_pending:
                    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(max(now+300,cv_retry_at(comicvine.HOUR_LIMIT)),*key))
                    continue
                if v and comicvine.cache_get('series-issues',str(v['id'])) is not None:
                    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',key)]
                    if len(rows)<=10000:
                        result=series_gap_result(pub,series,rows,cached_only=True)
                        persist_visible_coverage(pub,series,result,rows)
                        if result.get('state')=='matched' and result.get('provider','Comic Vine').startswith('Comic Vine') and not result.get('unknown_catalog'):
                            with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                                c.execute('DELETE FROM page_lookup_queue WHERE publisher=? AND series=?',key)
                                c.execute('INSERT OR REPLACE INTO page_lookup_retry VALUES (?,?,?)',(*key,now+86400))
                            continue
                # Only explicit Refresh Comic Vine (priority 3) uses the manual reserve.
                # Automatically queued adds and page visits must leave Discover headroom.
                user_requested=item['priority']>=3
                # Preserve explicit refresh requests; avoid spending quota to
                # re-enrich coverage already fully verified by local GCD.
                if not user_requested:
                    with db() as c: local=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',key)]
                    if len(local)<=10000:
                        local_result=series_gap_result(pub,series,local,cached_only=True)
                        if local_coverage_sufficient(local_result):
                            persist_visible_coverage(pub,series,local_result,local)
                            with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                                # A manual request arriving concurrently must survive.
                                removed=c.execute('DELETE FROM page_lookup_queue WHERE publisher=? AND series=? AND priority<3',key).rowcount
                                if removed:c.execute('INSERT OR REPLACE INTO page_lookup_retry VALUES (?,?,?)',(*key,now+86400))
                            continue
                cv_limit=comicvine.HOUR_LIMIT if user_requested else comicvine.AUTO_LIBRARY_LIMIT
                cv_ok=cv_available(cv_limit)
                gcd_ok=bool(v) and gcd_provider.available()
                if not cv_ok and not gcd_ok:
                    # A blocked provider is deferred, not a forever-running check.
                    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(max(now+15,cv_retry_at(cv_limit)),*key))
                    continue
                result={};PAGE_LOOKUP_ACTIVE=key
                try:
                    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',key)]
                    if len(rows)>10000:result={'state':'too_large'}
                    elif cv_ok:
                        with comicvine.background_requests(not user_requested):
                            result=series_gap_result(pub,series,rows,prefer_live=user_requested)
                    elif v:
                        result=gcd_provider.gaps(v,rows) or {'state':'temporary'}
                        if rows:save_coverage(pub,series,result,rows)
                except Exception:logging.exception('Queued series metadata failed')
                finally:PAGE_LOOKUP_ACTIVE=None
                state=result.get('state')
                with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                    if user_requested and not cv_ok and state=='matched':
                        # Local/GCD metadata is useful now, but don't silently discard a
                        # user's queued Comic Vine refresh while its allowance is full.
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(max(now+15,cv_retry_at(comicvine.HOUR_LIMIT)),*key))
                    elif state=='matched' and (result.get('unknown_catalog') or result.get('unknown_local')):
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(now+6*3600,*key))
                    elif state in ('matched','unmatched','checking','too_large'):
                        c.execute('DELETE FROM page_lookup_queue WHERE publisher=? AND series=?',key)
                        c.execute('INSERT OR REPLACE INTO page_lookup_retry VALUES (?,?,?)',(*key,now+(86400 if state in ('matched','unmatched') else 1800)))
                    else:
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(now+300,*key))
                break
        except Exception:logging.exception('Persistent metadata queue deferred')
        PAGE_LOOKUP_WAKE.wait(15);PAGE_LOOKUP_WAKE.clear()

def local_catalog_comparison(pub,series,local,coverage):
    base,start_year=comicvine.clean_series(series)
    return catalog_snapshot.compare_series(DATA/'catalog-snapshot.sqlite3',pub,base,start_year,local,coverage)

def series_overview(pub,series):
    if not pub or not series:raise ValueError('Select a series')
    with db() as c:
        stat=c.execute('SELECT file_count,cover_id,start_year FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
        local=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
    tracked=new_series.tracking(pub,series)
    if not stat and not tracked:raise KeyError()
    if len(local)>10000:raise ValueError('Series too large')
    r=series_gap_result(pub,series,local,cached_only=True)
    comparison=local_catalog_comparison(pub,series,local,r)
    persist_visible_coverage(pub,series,r,local)
    volume=canonical_volume(pub,series,tracked)
    synopsis=comicvine.volume_synopsis(volume)
    # Old metadata entries may have no description field at all; only user-requested
    # enrichment is queued for those entries. Expose pending state for UI polling.
    if volume and not comicvine.volume_synopsis_known(comicvine.current_known_volume(volume)):
        with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
            pending=c.execute('SELECT next_at FROM page_lookup_queue WHERE publisher=? AND series=? AND priority>=3',(pub,series)).fetchone()
        if pending:
            r['metadata_refreshing']=True
            if pending[0]>time.time()+30:r['metadata_deferred']=True;r['metadata_retry_at']=pending[0]
    if r.get('state') in ('unchecked','temporary','too_large') or (r.get('state')=='matched' and r.get('provider') not in (None,'Comic Vine') and comicvine.KEY.is_file() and not local_coverage_sufficient(r)):
        requested,next_at=enqueue_page_lookup(pub,series)
        now=int(time.time())
        verified=r.get('state')=='matched' and not r.get('unknown_catalog') and not r.get('unknown_local')
        # Complete local/Comic Vine catalogs stay usable while optional
        # enrichment runs in the background; never disable the refresh button.
        if not verified:
            if next_at>now+30 or not cv_available(comicvine.HOUR_LIMIT) or (PAGE_LOOKUP_ACTIVE!=(pub,series) and now-requested>90):
                r['metadata_deferred']=True;r['metadata_retry_at']=next_at if next_at>now else None
            elif r.get('state')=='matched':r['metadata_refreshing']=True;r['waiting']=PAGE_LOOKUP_ACTIVE!=(pub,series)
            else:r={'state':'checking','progress':0,'total':0,'waiting':PAGE_LOOKUP_ACTIVE!=(pub,series)}

    numbered={};extras=[]
    for file in local:
        ident=comicvine.identity(file,{})
        if ident:
            num=(r.get('number_aliases') or {}).get(ident[3],ident[3])
            numbered.setdefault(num,{'number':num,'title':'','date':None,'files':[]})['files'].append(file)
        else:extras.append({'number':None,'title':file['title'],'date':None,'files':[file]})
    if r.get('state')=='matched':
        for i in r['missing']:
            numbered.setdefault(i['number'],{'number':i['number'],'title':i.get('title') or '', 'date':i.get('store_date') or i.get('date'),'files':[]})
    scan=nzb_auto.scan_info(pub,series)
    for num,years in (scan.get('issues') or {}).items():
        if num not in numbered:
            numbered[num]={'number':num,'title':'','date':None,'files':[],'nzb_observed':True,'nzb_year':years[0] if len(years)==1 else None,'nzb_ambiguous':len(years)!=1}
        elif not numbered[num]['files']:
            numbered[num]['nzb_observed']=True
    checks={x['number']:x for x in new_series.source_checks(pub,series)}
    for job in reversed(downloads.list_jobs()):
        if same_target(job,pub,series) and job['status'] in ('unmatched','ambiguous','unavailable','temporary'):
            num=job['target']['number']
            if num not in checks or checks[num]['checked_at']<job['created']:
                checks[num]={'number':num,'state':job['status'],'checked_at':job['created'],'message':job.get('error')}
    ordered=sorted(numbered.values(),key=lambda x:float(x['number']))+sorted(extras,key=lambda x:x['title'].casefold())
    return {'publisher':pub,'series':series,'description':synopsis,'description_source':'Comic Vine' if synopsis else None,'year':stat['start_year'] if stat else tracked['start_year'],'cover_id':stat['cover_id'] if stat else '', 'cover_url':source_series_cover(pub,series) or (tracked.get('cover') if tracked else None),'file_count':len(local),'local_numbered':sum(bool(x['files']) for x in numbered.values()),'known_count':len(numbered),'known_missing':sum(not x['files'] for x in numbered.values()),'nzb_scan':scan,'metadata':{k:v for k,v in r.items() if k!='missing'},'issues':ordered,'checks':list(checks.values()),'follows':new_series.is_followed(pub,series),'snapshot_comparison':comparison}

HISTORY_VISIBILITY=DATA/'download-history-visibility.json'
HISTORY_VISIBILITY_LOCK=threading.Lock()
def history_visibility():
    try:
        d=json.loads(HISTORY_VISIBILITY.read_text())
        return {'cleared_at':float(d.get('cleared_at') or 0),'failed_cleared_at':float(d.get('failed_cleared_at') or 0),'hidden_unfiled_ids':sorted(set(x for x in d.get('hidden_unfiled_ids',[]) if isinstance(x,str) and re.fullmatch('[a-f0-9]{32}',x))),'hidden_terminal_entries':{k:float(v) for k,v in (d.get('hidden_terminal_entries') or {}).items() if isinstance(k,str) and re.fullmatch(r'(?:batch:)?[a-f0-9]{32}',k) and type(v) in (int,float) and 0<v<1e12}}
    except (OSError,ValueError,TypeError,AttributeError):return {'cleared_at':0,'failed_cleared_at':0,'hidden_unfiled_ids':[],'hidden_terminal_entries':{}}

def save_history_visibility(state):
    with tempfile.NamedTemporaryFile('w',dir=DATA,delete=False) as f:
        json.dump(state,f);f.flush();os.fsync(f.fileno());p=f.name
    os.replace(p,HISTORY_VISIBILITY)

def clear_history_view(kind='filed'):
    if kind not in ('filed','failed'):raise ValueError('Invalid history category')
    with HISTORY_VISIBILITY_LOCK:
        state=history_visibility()
        state['failed_cleared_at' if kind=='failed' else 'cleared_at']=time.time()
        save_history_visibility(state)
    return state

def dismiss_unfiled_history(ident,hidden=True):
    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident) or type(hidden) is not bool:raise ValueError('Invalid history entry')
    # Only the UI visibility changes. Keep the job, all duplicates, original
    # archive, automatic retry metadata and any already-filed issues intact.
    with HISTORY_VISIBILITY_LOCK:
        state=history_visibility()
        ids=set(state['hidden_unfiled_ids'])
        if hidden:
            with downloads.LOCK:
                job=downloads.JOBS.get(ident)
                if not job or job.get('status')!='complete' or job.get('filed') or not (job.get('target') or job.get('error')):raise ValueError('Only unfiled completed transfers can be cleared.')
            ids.add(ident)
        else:ids.discard(ident)
        state['hidden_unfiled_ids']=sorted(ids)
        save_history_visibility(state)
    return state

TERMINAL_HISTORY_STATES={'failed','unmatched','ambiguous','unavailable','temporary','interrupted','cancelled'}
def dismiss_transfer_history(ident,hidden=True):
    if not isinstance(ident,str) or not re.fullmatch(r'(?:batch:)?[a-f0-9]{32}',ident) or type(hidden) is not bool:raise ValueError('Invalid history entry')
    job=next((j for j in download_status() if j['id']==ident),None)
    if not hidden:
        with HISTORY_VISIBILITY_LOCK:
            state=history_visibility()
            state['hidden_terminal_entries'].pop(ident,None)
            state['hidden_unfiled_ids']=[x for x in state['hidden_unfiled_ids'] if x!=ident]
            save_history_visibility(state);return state
    if job and job.get('status') in TERMINAL_HISTORY_STATES:
        with HISTORY_VISIBILITY_LOCK:
            state=history_visibility()
            # Virtual lookup IDs can be reused by a fresh retry. Hide only
            # this creation time, never a later attempt at the same issue.
            state['hidden_terminal_entries'][ident]=float(job['created'])
            save_history_visibility(state);return state
    return dismiss_unfiled_history(ident,hidden)

def cancel_single_lookup(ident):
    if not isinstance(ident,str) or not re.fullmatch(r'batch:[a-f0-9]{32}',ident):raise ValueError('Invalid lookup entry')
    with BULK_MUTATION_LOCK:
        for item in new_series.bulk_status():
            if item['status'] not in ('pending','checking'):continue
            target={k:item[k] for k in ('publisher','series','number')}
            candidate='batch:'+hashlib.sha256(json.dumps(target).encode()).hexdigest()[:32]
            if candidate==ident:
                new_series.bulk_set(item['publisher'],item['series'],item['number'],'cancelled')
                return {'id':ident,'status':'cancelled'}
    raise ValueError('Lookup has already finished. Refresh the queue.')

def dismissed_bundle_pages():
    ids=history_visibility()['hidden_unfiled_ids']
    with downloads.LOCK:
        pages=set()
        for ident in ids:
            job=downloads.JOBS.get(ident) or {}
            target=job.get('target') or {}
            if job.get('filed') or target.get('kind')!='bundle':continue
            page=downloads.bundle_key(target.get('release_page'))
            if page:pages.add(page)
    return sorted(pages)


def completion_list(term='',sort='closest',page=1):
    # Only coverage with the current index signature is eligible. Never infer issue counts from filenames.
    clauses=["v.catalog>0","v.missing>0","v.owned>=0","v.owned+v.missing=v.catalog","v.state IN ('missing','unchecked')"]
    params=[int(time.time())]
    if term:
        clauses.append("(instr(lower(s.series),lower(?))>0 OR instr(lower(s.publisher),lower(?))>0)")
        params.extend([term,term])
    where=' WHERE '+' AND '.join(clauses)
    source="series_stats s JOIN cov.coverage v ON v.publisher=s.publisher AND v.series=s.series AND v.signature=s.signature AND v.expires>?"
    ordering={'closest':'1.0*v.owned/v.catalog DESC,v.missing ASC','missing':'v.missing DESC','newest':'s.start_year DESC'}.get(sort,'1.0*v.owned/v.catalog DESC,v.missing ASC')
    limit=24
    with db() as c:
        c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
        total=c.execute('SELECT count(*) FROM '+source+where,params).fetchone()[0]
        pages=max(1,(total+limit-1)//limit)
        page=max(1,min(page,pages))
        rows=c.execute("SELECT s.publisher,s.series,s.cover_id id,s.start_year year,v.owned,v.missing,v.catalog,v.state FROM "+source+where+" ORDER BY "+ordering+",s.series COLLATE NOCASE,s.publisher LIMIT ? OFFSET ?",params+[limit,(page-1)*limit]).fetchall()
    return dict(items=[dict(r) for r in rows],total=total,page=page,pages=pages,limit=limit)

def completion_detail(pub,series):
    # Read local indexes and cached metadata only; never launch a lookup or transfer.
    if not pub or not series:raise ValueError('Select a series')
    with db() as c:
        stat=c.execute('SELECT cover_id,start_year FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
        local=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
    if not stat:raise KeyError()
    r=series_gap_result(pub,series,local,cached_only=True)
    result={'publisher':pub,'series':series,'id':stat['cover_id'],'year':stat['start_year'],'state':r.get('state'),'issues':[]}
    result['snapshot_comparison']=local_catalog_comparison(pub,series,local,r)
    if r.get('state')!='matched' or not r.get('catalog_total'):
        return result
    owned=set(r.get('owned_numbers') or [])
    aliases=r.get('number_aliases') or {}
    files={}
    for f in local:
        ident=comicvine.identity(f,{})
        if ident:
            num=aliases.get(ident[3],ident[3])
            if num in owned:files.setdefault(num,[]).append(f)
    issues={i['number']:{'number':i['number'],'title':i.get('title') or '', 'date':i.get('store_date') or i.get('date'),'files':[],'owned':False} for i in r['missing']}
    for number in owned:
        if number in issues:continue
        ff=files.get(number,[])
        issues[number]={'number':number,'title':ff[0]['title'] if ff else '', 'date':None,'files':ff,'owned':True}
    jobs={}
    for j in download_status(pub,series):
        target=j.get('target') or {}
        number=aliases.get(target.get('number'),target.get('number'))
        if number and number not in jobs:
            jobs[number]={k:j.get(k) for k in ('status','received','total','filed','error')}
    for number,i in issues.items():
        if number in jobs:i['job']=jobs[number]
    result.update(owned=r['owned'],catalog=r['catalog_total'],missing=len(r['missing']),partial=bool(r.get('unknown_local') or r.get('unknown_catalog')),issues=sorted(issues.values(),key=lambda i:float(i['number'])))
    return result

class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args):
        if self.path.startswith('/api/') and '/cover' not in self.path:logging.info('%s '+format,self.client_address[0],*args)
    def headers_common(self):
        self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','same-origin')
        self.send_header('X-Frame-Options','DENY');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data: https://comicvine.gamespot.com https://comicvine1.cbsistatic.com https://comicvine2.cbsistatic.com https://getcomics.org https://i0.wp.com https://i1.wp.com https://i2.wp.com; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    def send_data(self,status,body,content_type='application/json; charset=utf-8',cache='no-store'):
        self.send_response(status);self.headers_common();self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control',cache);
        if getattr(self,'setup_cookie',None):self.send_header('Set-Cookie',self.setup_cookie)
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(body)
    def j(self,d,status=200):self.send_data(status,json.dumps(d,ensure_ascii=False).encode('utf8','replace'))
    def allowed_host(self):
        host=self.server.server_address[0]
        permitted=LAN if host==HOST else TAIL_NET if host==TAIL_HOST else None
        return permitted is not None and ipaddress.ip_address(self.client_address[0]) in permitted and self.headers.get('Host','').split(':')[0]==host
    def do_POST(self):
        try:
            if not self.allowed_host():
                return self.j({'error':'Local network access only'},403)
            if self.headers.get('Origin')!=f'http://{self.server.server_address[0]}:{PORT}':
                return self.j({'error':'Invalid request origin'},403)
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.j({'error':'Invalid request content type'},403)
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=8192:return self.j({'error':'Invalid request'},400)
            d=json.loads(self.rfile.read(n))
            if (setup_auth.ENABLED and self.path.startswith('/api/setup/')) or self.path=='/api/setup/key':return setup_auth.action(self,self.path,d)
            if not setup_auth.authenticated(self):return self.j({'error':'Sign in required.'},401)
            if self.path=='/api/library/scan/stop':return self.j(stop_library_scan())
            if self.path=='/api/library/scan':
                try:return self.j(start_library_scan(d.get('mode','auto')),202)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/series/metadata-refresh':
                pub,series=str(d.get('publisher',''))[:300],str(d.get('series',''))[:400]
                with db() as c:known=c.execute('SELECT 1 FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
                if not known:return self.j({'error':'Series not found.'},404)
                if not comicvine.KEY.is_file():return self.j({'error':'Configure a Comic Vine key in Settings first.'},422)
                now=int(time.time());retry_at=cv_retry_at(comicvine.HOUR_LIMIT)
                with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                    c.execute('DELETE FROM page_lookup_retry WHERE publisher=? AND series=?',(pub,series))
                    c.execute('INSERT INTO page_lookup_queue VALUES (?,?,?,?,3) ON CONFLICT(publisher,series) DO UPDATE SET next_at=excluded.next_at,requested=excluded.requested,priority=3',(pub,series,now,retry_at))
                PAGE_LOOKUP_WAKE.set()
                return self.j({'message':'Comic Vine metadata lookup queued; automatically resumes when allowance returns.' if retry_at>now else 'Comic Vine metadata lookup queued.','retry_at':retry_at if retry_at>now else None},202)
            if self.path.startswith('/api/nzb/'):return self.j({'error':'NZB support is disabled.'},404)
            if self.path=='/api/nzb/scan':
                try:
                    pub,series=str(d.get('publisher',''))[:300],str(d.get('series',''))[:400]
                    with db() as c:known=c.execute('SELECT 1 FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
                    if not known:raise ValueError('Select a library series.')
                    return self.j(nzb_auto.queue_scan(pub,series),202)
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
            if self.path=='/api/nzb/auto':
                try:
                    mode=str(d.get('mode','check'))
                    targets=nzb_auto_targets(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],str(d['number'])[:16] if d.get('number') is not None else None,bool(d.get('matched_only')))
                    return self.j(nzb_auto.queue(targets,mode),202)
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
            if self.path in ('/api/nzb/settings','/api/nzb/test','/api/nzb/submit'):
                try:
                    if self.path=='/api/nzb/settings':return self.j(nzb.configure(d))
                    if self.path=='/api/nzb/test':return self.j(nzb.test())
                    return self.j(submit_nzb(d),201)
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
            if self.path=='/api/health/rescan':
                try:return self.j(library_health.rescan(),202)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/following/unfollow':
                return self.j({'followed':new_series.set_followed(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],False)})
            if self.path=='/api/following':
                try:return self.j(follow_existing_series(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400]),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/notifications/preferences':
                try:return self.j(release_alert_state(release_notifications.set_preference(d.get('kind'),d.get('enabled'))))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/notifications/ntfy':
                try:return self.j(release_notifications.set_ntfy_settings(d.get('server'),d.get('topic')))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/notifications/read':return self.j(release_alert_state(release_notifications.mark_read()))
            if self.path=='/api/notifications/clear':return self.j(release_alert_state(release_notifications.clear_inbox()))
            if self.path=='/api/settings/auto-backfill':
                try:return self.j(new_series.set_backfill(d.get('enabled')))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/catalog-snapshot/add':
                try:return self.j(add_snapshot_series(d),201)
                except ValueError as e:return self.j({'error':str(e)},422)
                except (OSError,sqlite3.Error):return self.j({'error':'Local catalog unavailable. Try again.'},503)
            if self.path=='/api/new-series/add':
                try:return self.j(register_new_series(d.get('id'),explicit_add=True),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/downloads/history/dismiss':
                try:return self.j(dismiss_transfer_history(d.get('id'),d.get('hidden')))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/downloads/history/clear':
                try:return self.j(clear_history_view(d.get('kind','filed')))
                except ValueError as e:return self.j({'error':str(e)},400)
            if self.path=='/api/downloads':return self.j(downloads.enqueue(d.get('url'),d.get('filename')),201)
            if self.path=='/api/source-releases/match-add':
                try:return self.j(match_and_add_release(str(d.get('page',''))[:500]),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/source-releases/download' and source_downloads_enabled():
                try:result,status=queue_selected_release(str(d.get('page',''))[:500])
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
                return self.j(result,status)
            if self.path=='/api/source-releases/bundle-metadata':
                try:return self.j(manual_bundle_metadata(str(d.get('page',''))[:500]))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/source-releases/check':
                try:return self.j(source_releases.verify(str(d.get('page',''))[:500]))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/sources/check':
                try:return self.j(check_issue_source(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],str(d.get('number',''))[:16]))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path in ('/api/downloads/series','/api/sources/series'):
                try:return self.j(queue_series_batch(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],check_only=self.path=='/api/sources/series'),202)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/downloads/getcomics':
                try:result,status=queue_issue(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],str(d.get('number',''))[:16])
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
                return self.j(result,status)

            if self.path=='/api/downloads/lookup/cancel':
                try:return self.j(cancel_single_lookup(d.get('id')))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/downloads/queue-pause':
                result=downloads.set_queue_paused(d.get('paused'));BULK_WAKE.set();AUTO_WAKE.set()
                return self.j(result)
            if self.path=='/api/downloads/cancel-clear':
                with BULK_MUTATION_LOCK,SOURCE_QUEUE_LOCK:
                    cancelled_checks=new_series.bulk_cancel_all()+nzb_auto.cancel_all()
                    cancelled=downloads.cancel_clear_queue()
                    for j in nzb.jobs():
                        if j['status'] in ('queued','downloading','paused'):
                            try:nzb.control(j['id'],'cancel');cancelled+=1
                            except ValueError:pass

                return self.j({'cancelled':cancelled,'cancelled_checks':cancelled_checks})
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/(pause|resume)',self.path)
            if m and nzb.has_job(m[1]):return self.j(nzb.control(m[1],m[2]))
            if m:return self.j(downloads.pause(m[1]) if m[2]=='pause' else downloads.resume(m[1]))
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/cancel',self.path)
            if m and nzb.has_job(m[1]):return self.j(nzb.control(m[1],'cancel'))
            if m:return self.j(downloads.cancel(m[1]))
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/staged-action',self.path)
            if m:
                try:return self.j(downloads.manage_staged(m[1],d.get('action'),d.get('confirmed')))
                except ValueError as e:return self.j({'error':str(e)},422)
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/retry-filing',self.path)
            if m:return self.j(downloads.retry_filing(m[1]))
            return self.j({'error':'Not found'},404)
        except (ValueError,TypeError,AttributeError):return self.j({'error':'Invalid download request or duplicate file'},422)
        except (OSError,sqlite3.Error):return self.j({'error':'Download service unavailable'},503)
    def do_HEAD(self):self.do_GET()
    def do_GET(self):
        try:
            if not self.allowed_host():
                return self.j({'error':'Local network access only'},403)
            u=urllib.parse.urlsplit(self.path);q=urllib.parse.parse_qs(u.query);path=u.path
            def get(k,default=''):return q.get(k,[default])[0]
            if path=='/api/setup/status':return self.j(setup_auth.status(self))
            if path.startswith('/api/') and not setup_auth.authenticated(self):return self.j({'error':'Sign in required.'},401)
            if path.startswith('/api/nzb/'):return self.j({'error':'NZB support is disabled.'},404)
            if path=='/api/nzb/settings':return self.j(nzb.status())
            if path=='/api/nzb/resolve':return self.j(nzb_resolve_publisher(get('id')[:32]))
            if path=='/api/nzb/search':
                try:return self.j(nzb_search_results(get('q'),get('offset','0'),get('publisher'),get('series'),get('number')))
                except (ValueError,ET.ParseError) as e:return self.j({'error':'NZB search failed. Check the configured connection or retry shortly.'},422)
            m=re.fullmatch(r'/api/source-releases/cover/([a-f0-9]{32})\.webp',path)
            if m:
                asset=discover_cv_covers.DIR/(m[1]+'.webp')
                return self.send_data(200,asset.read_bytes(),'image/webp','private, max-age=86400')
            if path=='/api/source-releases/transfers':return self.j(discover_transfer_status(get('page')[:500] or None))
            if path=='/api/source-releases/details':return self.j(discover_issue_details(get('page')))
            if path=='/api/downloads/queue':
                usage=downloads.queue_usage()
                usage['queue_count']=sum(j['status'] in ('lookup_queued','finding','queued','downloading','filing','paused','pausing') for j in download_status())
                return self.j(usage)
            if path=='/api/downloads':
                pub,series=get('publisher')[:300],get('series')[:400]
                return self.j({'jobs':download_status(pub,series),'checks':new_series.source_checks(pub,series),'nzb_checks':nzb_auto.checks(pub,series),'nzb_scan':nzb_auto.scan_info(pub,series)} if pub and series else {'jobs':download_status(),'queue_paused':downloads.queue_paused(),'history_cleared_at':history_visibility()['cleared_at'],'failed_history_cleared_at':history_visibility()['failed_cleared_at'],'hidden_unfiled_ids':history_visibility()['hidden_unfiled_ids'],'hidden_terminal_entries':history_visibility()['hidden_terminal_entries'],'dismissed_bundle_pages':sorted(set(dismissed_bundle_pages())|set(downloads.processed_bundle_pages())),'processed_bundle_pages':downloads.processed_bundle_pages(),'bundle_blocklist':downloads.blocked_bundle_pages()})
            if path=='/api/completion':return self.j(completion_list(get('q')[:160],get('sort'),max(1,int(get('page','1')))))
            if path=='/api/completion/detail':return self.j(completion_detail(get('publisher')[:300],get('series')[:400]))
            if path=='/api/series/overview':return self.j(series_overview(get('publisher')[:300],get('series')[:400]))
            if path=='/api/following':return self.j({'items':following_summary()})
            if path=='/api/notifications':return self.j(release_alert_state())
            if path=='/api/notifications/ntfy':return self.j(release_notifications.ntfy_settings())
            if path=='/api/settings':return self.j(new_series.settings())
            if path=='/api/new-series':return self.j(discovery_list())
            if path=='/api/source-releases/random':return self.j(random_discover(get('exclude')[:500]))
            if path=='/api/catalog-snapshot':
                try:
                    stat=DB.stat()
                    owned=snapshot_owned_identities(stat.st_ino,stat.st_mtime_ns,stat.st_size)
                    path=DATA/'catalog-snapshot.sqlite3'
                    ready=actionable_catalog_groups(str(path),path.stat().st_mtime_ns,gcd_local.INDEX.stat().st_mtime_ns) if path.is_file() and gcd_local.ready() else frozenset()
                    volume_owned=snapshot_group_ownership(str(path),path.stat().st_mtime_ns,gcd_local.INDEX.stat().st_mtime_ns,stat.st_ino,stat.st_mtime_ns,stat.st_size) if ready else {}
                    membership=snapshot_library_membership(str(path),path.stat().st_mtime_ns,gcd_local.INDEX.stat().st_mtime_ns,stat.st_ino,stat.st_mtime_ns,stat.st_size) if ready else {}
                    return self.j(catalog_snapshot.browse(path,get('q')[:160],'Single issue',get('category'),int(get('page','1')),get('missing','1')=='1',owned,get('sort','newest'),actionable=ready,volume_owned=volume_owned,library_groups=membership))
                except ValueError:return self.j({'error':'Invalid catalog filter'},422)
                except (OSError,sqlite3.Error):return self.j({'error':'Local catalog unavailable'},503)
            if path=='/api/source-releases/search':return self.j(discover_search(get('q')[:100],int(get('start') or 1)))
            if path=='/api/source-releases':return self.j(source_feed())
            if path=='/api/coverage/status':return self.j(scan_status())
            if path=='/api/library/scan':return self.j(library_scan_status())
            if path=='/api/sources/getcomics':
                result,name=source_issue(get('publisher')[:300],get('series')[:400],get('number')[:16])
                return self.j({k:v for k,v in result.items() if k!='direct'})

            if path=='/api/status':
                if not DB.exists():return self.j({'ready':False,'indexing':INDEX_LOCK.locked(),'error':INDEX_ERROR},503)
                with db() as c:result={r['key']:int(r['value']) for r in c.execute('SELECT * FROM summary')}
                return self.j(dict(result,ready=True,indexing=INDEX_LOCK.locked()))
            if path=='/api/facets':
                with db() as c:
                    pubs=[dict(r) for r in c.execute('SELECT publisher AS name,count(*) AS count FROM comics GROUP BY publisher ORDER BY publisher COLLATE NOCASE')]
                    years=[dict(r) for r in c.execute('SELECT year,count(*) AS count FROM comics GROUP BY year ORDER BY year DESC')]
                return self.j({'publishers':pubs,'years':years})
            if path=='/api/health':return self.j(library_health.overview(get('kind','errors'),get('publisher')[:300],get('q')[:160],max(1,int(get('page','1')))))
            if path=='/api/insights':
                with db() as c:
                    stats=dict(c.execute("SELECT count(*) total,count(DISTINCT CASE WHEN publisher NOT IN ('Extras','Doubles') THEN publisher END) publisher_count,count(year) known_year,min(year) oldest_year,max(year) newest_year FROM comics").fetchone())
                    storage=c.execute("SELECT value FROM summary WHERE key='total_bytes'").fetchone()
                    stats['total_bytes']=int(storage[0]) if storage else None
                    stats['unknown_year']=stats['total']-stats['known_year']
                    stats['series_count']=c.execute("SELECT count(*) FROM (SELECT 1 FROM comics WHERE publisher NOT IN ('Extras','Doubles') GROUP BY publisher,series)").fetchone()[0]
                    stats['publishers']=[dict(r) for r in c.execute("SELECT publisher name,count(*) count FROM comics WHERE publisher NOT IN ('Extras','Doubles') GROUP BY publisher ORDER BY count DESC,publisher LIMIT 10")]
                    stats['series']=[dict(r) for r in c.execute("SELECT series name,publisher,count(*) count FROM comics WHERE publisher NOT IN ('Extras','Doubles') GROUP BY publisher,series ORDER BY count DESC,series LIMIT 10")]
                    peak=c.execute('SELECT year,count(*) count FROM comics WHERE year IS NOT NULL GROUP BY year ORDER BY count DESC,year DESC LIMIT 1').fetchone()
                    stats['peak_year']=dict(peak) if peak else None
                    stats['formats']=[dict(r) for r in c.execute('SELECT format,count(*) count FROM comics GROUP BY format ORDER BY count DESC')]
                    stats['decades']=[dict(r) for r in c.execute('SELECT year/10*10 decade,count(*) count FROM comics WHERE year IS NOT NULL GROUP BY decade ORDER BY decade')]
                return self.j(stats)
            if path=='/api/series/gaps':
                pub=get('publisher')[:300];series=get('series')[:400]
                if not pub or not series:return self.j({'error':'Select a series'},400)
                with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
                if not rows and not new_series.tracking(pub,series):return self.j({'error':'Series not found'},404)
                if len(rows)>10000:return self.j({'state':'too_large'})
                result=series_gap_result(pub,series,rows)
                return self.j(result)
            if path=='/api/series':
                term=get('q').strip()[:160];pub=get('publisher')[:300];year=get('year');status=get('coverage');page=max(1,min(20000,int(get('page','1'))));limit=max(1,min(60,int(get('limit','36'))))
                clauses=[];params=[int(time.time())];tokens=re.findall(r'\w+',term,flags=re.UNICODE)[:12]
                if pub:clauses.append('s.publisher=?');params.append(pub)
                if tokens:
                    # Series search deliberately excludes issue filenames and issue titles.
                    clauses.append("series_matches(s.series,?)")
                    params.append(term)
                if year=='unknown':clauses.append('s.year IS NULL')
                elif year:
                    clauses.append('(s.start_year=? OR EXISTS(SELECT 1 FROM comics c WHERE c.publisher=s.publisher AND c.series=s.series AND c.year=?))');params.extend([int(year),int(year)])
                available=available_missing_counts() if status=='available' else {}
                recent=recently_added_series() if status=='recent' else {}
                if status=='available':clauses.append("source_available(s.publisher,s.series)>0")
                elif status=='missing':clauses.append("(v.state='missing' OR s.file_count=0)")
                elif status=='complete':clauses.append("v.state='complete'")
                elif status=='unchecked':clauses.append("s.file_count>0 AND (v.state IS NULL OR v.state='unchecked')")
                where=(' WHERE '+' AND '.join(clauses)) if clauses else ''
                src="series_stats s LEFT JOIN cov.coverage v ON v.publisher=s.publisher AND v.series=s.series AND v.signature=s.signature AND v.expires>? LEFT JOIN cov.attempts a ON a.publisher=s.publisher AND a.series=s.series AND a.signature=s.signature"
                with db() as c:
                    def series_matches(name, query):
                        words=re.findall(r'\w+',name.casefold())
                        needles=re.findall(r'\w+',query.casefold())[:12]
                        return int(all(any(w.startswith(n) for w in words) for n in needles) or any(''.join(words[i:]).startswith(''.join(needles)) for i in range(len(words))))
                    c.create_function('series_matches',2,series_matches,deterministic=True)
                    c.create_function('source_available',2,lambda p,t:available.get((p,t),0),deterministic=True)
                    c.create_function('recent_added',2,lambda p,t:recent.get((p,t),0),deterministic=True)
                    c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
                    total=c.execute('SELECT count(*) FROM '+src+where,params).fetchone()[0]
                    page=min(page,max(1,(total+limit-1)//limit))
                    rows=c.execute("SELECT s.publisher,s.series,s.file_count,COALESCE(s.start_year,s.year) year,s.cover_id id,CASE WHEN v.state IN ('complete','missing') THEN v.state WHEN a.state='unmatched' THEN 'unmatched' WHEN a.state IN ('partial','too_large') THEN 'unverified' ELSE 'unchecked' END coverage, v.missing,v.owned,v.catalog,source_available(s.publisher,s.series) available_missing FROM "+src+where+(" ORDER BY available_missing DESC,s.start_year DESC,s.series COLLATE NOCASE,s.publisher" if status=='available' else " ORDER BY recent_added(s.publisher,s.series) DESC,s.start_year DESC,s.series COLLATE NOCASE,s.publisher" if status=='recent' else " ORDER BY s.start_year DESC,s.series COLLATE NOCASE,s.publisher")+" LIMIT ? OFFSET ?",params+[limit,(page-1)*limit]).fetchall()
                items=[dict(r) for r in rows]
                registered_covers=source_series_covers()
                for item in items:
                    exact=registered_covers.get((item['publisher'],item['series']))
                    if exact:item['cover_url']=exact
                    if not item['id']:
                        tracked=new_series.tracking(item['publisher'],item['series'])
                        if tracked:
                            item['cover_url']=exact or tracked['cover']
                            if item['coverage']=='unchecked':item['coverage']='missing';item['missing']=tracked['count']
                        elif not exact:item['cover_url']=None
                return self.j({'items':items,'total':total,'page':page,'limit':limit,'pages':max(1,(total+limit-1)//limit)})
            if path=='/api/comics':
                term=get('q').strip()[:160];publisher=get('publisher')[:300];series=get('series')[:400];year=get('year');page=max(1,min(20000,int(get('page','1'))));limit=max(1,min(60,int(get('limit','36'))))
                clauses=[];params=[];src='comics c'
                tokens=re.findall(r'\w+',term,flags=re.UNICODE)[:12]
                if tokens:
                    src='search s CROSS JOIN comics c ON c.rowid=s.rowid';clauses.append('search MATCH ?');params.append(' AND '.join('"'+t.replace('"','')+'"*' for t in tokens))
                if publisher:clauses.append('c.publisher=?');params.append(publisher)
                if series:clauses.append('c.series=?');params.append(series)
                if year=='unknown':clauses.append('c.year IS NULL')
                elif year:clauses.append('c.year=?');params.append(int(year))
                where=(' WHERE '+' AND '.join(clauses)) if clauses else ''
                order='c.title COLLATE NATURAL_TITLE,c.id' if series else 'c.year DESC,c.title COLLATE NOCASE,c.id'
                with db() as c:
                    if series:c.create_collation('NATURAL_TITLE',lambda a,b:(natural(a)>natural(b))-(natural(a)<natural(b)))
                    total=c.execute('SELECT count(*) FROM '+src+where,params).fetchone()[0]
                    page=min(page,max(1,(total+limit-1)//limit))
                    rows=c.execute('SELECT c.id,c.publisher,c.series,c.title,c.year,c.format FROM '+src+where+' ORDER BY '+order+' LIMIT ? OFFSET ?',params+[limit,(page-1)*limit]).fetchall()
                return self.j({'items':[dict(r) for r in rows],'total':total,'page':page,'limit':limit,'pages':max(1,(total+limit-1)//limit)})
            m=re.fullmatch(r'/api/comics/([a-f0-9]{32})(?:/(cover|pages|details|metadata)(?:/(\d+))?)?',path)
            if m:
                row,p=record(m[1]);kind=m[2]
                if kind=='metadata' and m[3] is None:
                    st=p.stat();local=embedded_metadata(str(p),st.st_mtime_ns,st.st_size)
                    if local.get('summary'):return self.j({'state':'local','metadata':local})
                    return self.j(comicvine.match(row,local))
                if not SEMA.acquire(timeout=25):return self.j({'error':'Reader busy, please retry'},503)
                try:
                    if kind=='details' and m[3] is None:return self.j(details(row,p))
                    if kind=='cover':return self.send_data(200,cover(p,row['id']),'image/jpeg','private, max-age=3600')
                    if kind=='pages' and m[3] is not None:return self.send_data(200,render(p,int(m[3])-1),'image/jpeg','private, max-age=3600')
                    if not kind or kind=='pages':
                        fmt,pages=get_manifest(p);return self.j(dict(public(row),pages=len(pages),format=fmt.upper()))
                finally:SEMA.release()
            if path.startswith('/api/'):return self.j({'error':'Not found'},404)
            if path=='/':p=DIST/'index.html'
            elif path.startswith('/assets/'):
                p=(DIST/path.lstrip('/')).resolve()
                if DIST.resolve() not in p.parents:raise KeyError()
            else:raise KeyError()
            return self.send_data(200,p.read_bytes(),mimetypes.guess_type(str(p))[0] or 'application/octet-stream','public, max-age=31536000, immutable' if path.startswith('/assets/') else 'no-cache')
        except (KeyError,FileNotFoundError):self.j({'error':'Comic or page not found'},404)
        except (ValueError,OverflowError):self.j({'error':'Invalid request or unreadable comic'},422)
        except (sqlite3.Error,OSError,TimeoutError,UnidentifiedImageError) as e:
            logging.warning('Read failed: %s',type(e).__name__);self.j({'error':'Comic or index temporarily unavailable'},503)
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:
            logging.exception('Unexpected reader error');self.j({'error':'Could not open comic'},422)

if __name__=='__main__':
    init_coverage()
    if DB.exists():
        with sqlite3.connect(DB,timeout=20) as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='series_stats'").fetchone():
                rebuild_series_stats(c);c.commit()
            else:init_series_stats(c);add_tracked_placeholders(c);c.commit()
    remember_cached_coverage()

    if '--retry-held-bundle' in sys.argv:
        ident=sys.argv[sys.argv.index('--retry-held-bundle')+1]
        job=downloads.JOBS.get(ident)
        if not job or job.get('target',{}).get('kind')!='bundle':raise SystemExit('No held bundle')
        result=downloads.retry_filing(ident)
        print(json.dumps({'filed':result.get('filed'),'counts':(result.get('bundle_result') or {}).get('counts'),'error':result.get('error')}))
        sys.exit(0 if result.get('filed') else 1)
    if '--file-completed' in sys.argv:
        _,ident,pub,series,num,year=sys.argv[1:]
        with downloads.LOCK:
            job=downloads.JOBS.get(ident)
            if not job or job['status']!='complete' or job.get('filed'):raise SystemExit('No completed staged job')
            target=dict(publisher=pub,series=series,number=num,year=year)
            src=downloads.OUT/job['filename']
        dest=file_into_series(src,target)
        with downloads.LOCK:
            job.update(target=target,filed=True,filename=dest.name,location=str(dest),error=None,finished=time.time());downloads.persist()
        print('Filed:',dest);sys.exit(0)
    if '--index' in sys.argv:make_index();sys.exit(0 if DB.exists() and not INDEX_ERROR else 1)
    if DB.exists() and os.environ.get('COMICS_CV_SCAN_ONLY')!='1' and os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1':reconcile_test_inbox()
    threading.Thread(target=index_loop,daemon=True).start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=offline_scan_loop,daemon=True,name='gcd-offline-coverage').start()
    prioritize_recent_metadata()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=page_lookup_loop,daemon=True,name='series-page-metadata').start()
    threading.Thread(target=comicvine.run_background,args=(large_scan_loop,),daemon=True,name='large-series-metadata').start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=gcd_scan_loop,daemon=True,name='gcd-metadata').start()
    if os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))!='1':
        threading.Thread(target=comicvine.run_background,args=(scan_loop,),daemon=True,name='comicvine-coverage').start()
        threading.Thread(target=comicvine.run_background,args=(discovery_loop,),daemon=True,name='new-series-discovery').start()
        threading.Thread(target=source_feed_loop,daemon=True,name='getcomics-releases').start()
        threading.Thread(target=comicvine.run_background,args=(source_metadata_loop,),daemon=True,name='release-series-counts').start()
        threading.Thread(target=comicvine.run_background,args=(auto_download_loop,),daemon=True,name='new-series-auto-download').start()
    else:
        threading.Thread(target=comicvine.run_background,args=(manual_library_scan_loop,),daemon=True,name='comicvine-coverage').start()
        if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
            threading.Thread(target=test_source_feed_loop,daemon=True,name='test-feed-twice-daily').start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=comicvine.run_background,args=(bundle_metadata_loop,),daemon=True,name='bundle-catalog-preflight').start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=comicvine.run_background,args=(held_bundle_loop,),daemon=True,name='held-bundle-recovery').start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=comicvine.run_background,args=(discover_cv_covers.loop,source_feed,resolve_release_volume,lambda:DISCOVERY_SOURCE_WINDOW.is_set() and not source_user_work_pending()),daemon=True,name='discover-cv-covers').start()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        downloads.start_workers()
    if os.environ.get('COMICS_CV_SCAN_ONLY')!='1':
        threading.Thread(target=bulk_download_loop,daemon=True,name='series-bulk-download').start()
    def tailnet_listener():
        while True:
            try:
                with ThreadingHTTPServer((TAIL_HOST,PORT),Handler) as listener:
                    logging.info('Listening on private Tailscale address %s',TAIL_HOST)
                    listener.serve_forever()
            except OSError:
                logging.warning('Tailscale address not ready; LAN service remains available')
                time.sleep(15)
    if TAIL_HOST:threading.Thread(target=tailnet_listener,daemon=True,name='tailscale-listener').start()
    ThreadingHTTPServer((HOST,PORT),Handler).serve_forever()
