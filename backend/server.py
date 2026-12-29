#!/usr/bin/env python3
"""Read-only LAN comic index and page API. Never extracts archives to disk."""
import os, re, sys, io, json, time, sqlite3, hashlib, pathlib, mimetypes, subprocess, selectors, threading, functools, tempfile, ipaddress, tarfile, zipfile, urllib.parse, logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image, ImageOps, UnidentifiedImageError
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
import shutil,itertools,queue
import comicvine
import setup_auth
import downloads
import getcomics
import new_series
import gcd_provider
import gcd_local
import source_releases
import discover_cv_covers
import library_health
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'; DATA.mkdir(mode=0o700,exist_ok=True)
CONFIG_FILE=DATA/'server-config.json'
CONFIG=json.loads(CONFIG_FILE.read_text()) if CONFIG_FILE.is_file() else {}
def setting(name,default):
    return os.environ.get('COMICS_'+name.upper(),CONFIG.get(name,default))
ROOT=pathlib.Path(setting('root','/comics')).resolve()
DB=DATA/'archive.sqlite3'; COVERS=DATA/'covers'; COVERS.mkdir(mode=0o700,exist_ok=True)
DIST=BASE/'dist'; COVERAGE_DB=DATA/'series-coverage.sqlite3'
SCAN_STATE={'state':'starting','current':None,'next_at':None}; SCAN_BACKGROUND_LIMIT=comicvine.HOUR_LIMIT; SCAN_INTERVAL=5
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
def source_series_cover(pub,series):
    try:manifest=json.loads((DATA/'discover-covers.json').read_text())
    except (OSError,ValueError):manifest={}
    manifest={**discover_cv_covers.cached(),**manifest}
    raw={i['page']:i for i in source_releases.read()['items']}
    for page,folder in source_releases.registrations().items():
        if tuple(folder)!=(pub,series):continue
        cover=(manifest.get(page) or {}).get('cover')
        if isinstance(cover,str) and cover.startswith(('/assets/discover/','/api/source-releases/cover/')):return cover
        cover=(raw.get(page) or {}).get('cover')
        if isinstance(cover,str) and cover.startswith('https://getcomics.org/'):return cover
    return None
def add_tracked_placeholders(c):
    for item in new_series.tracked():
        v=item['value'];pub=item['publisher'];series=item['series']
        c.execute('INSERT OR IGNORE INTO series_stats VALUES (?,?,?,?,?,?,?)',(pub,series,0,v['start_year'],'','tracked:'+str(item['id']),v['start_year']))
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
def source_feed_loop():
    while True:
        try:
            if source_releases.read()['updated']<time.time()-7200:
                source_releases.refresh();SOURCE_FEED_STATE['error']=None
        except Exception:SOURCE_FEED_STATE['error']='Source feed temporarily unavailable; saved releases retained.'
        time.sleep(300)
def test_source_feed_loop():
    # Twice daily at 11:00/23:00 UTC (6am/6pm Eastern in winter).
    # A genuinely fresh installation gets one initial feed check, then the
    # two regular slots. Do not refresh a populated cache on every restart.
    if (not source_releases.read()['updated'] or (len(source_releases.read()['items'])<100 and source_releases.read()['updated']<time.time()-7200)) and getcomics.pause_until()<=time.time():
        try:
            source_releases.refresh();SOURCE_FEED_STATE['error']=None
        except Exception:
            SOURCE_FEED_STATE['error']='Initial release feed not available yet; next scheduled check will retry.'
    while True:
        now=time.time()
        slot=next(t for t in (int(now//86400)*86400+39600,int(now//86400)*86400+82800,int(now//86400+1)*86400+39600) if t>now)
        time.sleep(max(1,slot-now))
        if getcomics.pause_until()>time.time():
            continue
        try:
            source_releases.refresh();SOURCE_FEED_STATE['error']=None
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

def source_feed():
    raw=source_releases.read();checks=source_releases.checks()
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
    names={comicvine.publisher(x['publisher']):x['publisher'] for x in local+known}
    standard={'marvel':'Marvel','dccomics':'DC Comics','image':'Image Comics','darkhorsecomics':'Dark Horse Comics','dynamiteentertainment':'Dynamite Entertainment','boomstudios':'BOOM! Studios','idwpublishing':'IDW Publishing','archiecomics':'Archie Comics','titancomics':'Titan Comics','valiantentertainment':'Valiant Entertainment','onipress':'Oni Press','madcavestudios':'Mad Cave Studios','rebellion':'Rebellion','fantagraphics':'Fantagraphics','vaultcomics':'Vault Comics'}
    alias={'dynamite':'dynamiteentertainment','idw':'idwpublishing','madcave':'madcavestudios','archie':'archiecomics','boom':'boomstudios','fantagraphicsbooks':'fantagraphics','titan':'titancomics','ignitionpress':'ignitionpress'}
    def key_pub(x):
        k=comicvine.publisher(x)
        return alias.get(k,k)
    index={}
    for x in local:
        title,_=comicvine.clean_series(x['series']);index.setdefault((key_pub(x['publisher']),comicvine.norm(title)),[]).append(x)
    cvindex={}
    for x in known:cvindex.setdefault((key_pub(x['publisher']),comicvine.norm(x['title'])),[]).append(x)
    registrations=source_releases.registrations();metadata=source_releases.metadata()
    local_exact={(i['publisher'],i['series']):i for i in local}
    items=[]
    for r in raw['items']:
        if r['page'].startswith(getcomics.ORIGIN+'/marvel/'):pub='marvel'
        elif r['page'].startswith(getcomics.ORIGIN+'/dc/'):pub='dccomics'
        else:
            tags={key_pub(t) for t in r['tags']} & (set(names)|set(new_series.ENGLISH)|set(standard))
            pub=next(iter(tags)) if len(tags)==1 else ''
        normalized=comicvine.norm(r['title'])
        if normalized=='isawspawnatwistedchristmastale' and r['year']==2026 and pub=='image':normalized='isawspawn'
        candidates=[i for i in index.get((pub,normalized),[]) if i['start_year'] and int(i['start_year'])<=r['year']+1] if pub else []
        if r['number']=='1':
            newest=[i for i in candidates if abs(int(i['start_year'])-r['year'])<=1]
            candidates=newest
        possible=[v for v in cvindex.get((pub,normalized),[]) if abs(int(v['start_year'])-r['year'])<=1] if pub else []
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
            exact=[i for i in index.get((key_pub(gcd['publisher']),comicvine.norm(gcd['title'])),[]) if i['start_year']==gcd['start_year']]
            if len(exact)==1:matched=exact[0]
        if not matched and v and v['id'] in tracked:
            t=tracked[v['id']];matched={'publisher':t['publisher'],'series':t['series'],'file_count':0}
        item={**r,'publisher':names.get(pub) or (v['publisher'] if v else gcd['publisher'] if gcd else None),'local':None,'candidate':None,'gcd_metadata':gcd,'source_check':checks.get(r['page'])}
        registered=registrations.get(r['page'])
        if registered:matched=local_exact.get(tuple(registered)) or matched
        saved=(metadata.get(r['page']) or {}).get('value')
        count=None;local_count=None
        if not registered and (not matched or gcd or saved or v):
            try:local_count=gcd_local.release_count(item)
            except (sqlite3.Error,OSError,ValueError,TypeError):pass
        identity=saved or (v if r['number']=='1' else None) or gcd or local_count
        if identity and not registered:
            exact=[i for i in index.get((key_pub(identity['publisher']),comicvine.norm(identity['title'])),[]) if i['start_year']==identity['start_year']]
            # Multiple folder variants for the same verified title/publisher/year
            # are already in the catalog. Prefer the established populated folder.
            if exact:matched=sorted(exact,key=lambda i:(-i['file_count'],i['series'].casefold()))[0]
            else:matched=None
        if matched:item['local']={'publisher':matched['publisher'],'series':matched['series'],'files':matched['file_count']}
        elif v:item['candidate']={k:v[k] for k in ('id','title','publisher','start_year','cover','count')}
        if v and int(v.get('count') or 0)>0:count={'count':int(v['count']),'estimated':False,'provider':'Comic Vine'}
        elif saved and int(saved.get('count') or 0)>0:count={'count':int(saved['count']),'estimated':False,'provider':'Comic Vine'}
        elif not matched:count=local_count
        public=preview_seed.get(r['page'],{})
        item['publisher']=item['publisher'] or (saved or {}).get('publisher') or public.get('publisher') or standard.get(pub)
        item['series_count']=count or public.get('series_count')
        item['cover']=(cover_manifest.get(r['page']) or {}).get('cover') or (cv_covers.get(r['page']) or {}).get('cover') or r.get('cover')
        items.append(item)
    return {'updated':raw['updated'],'items':items,'error':SOURCE_FEED_STATE['error'],'preview':preview,'downloads_enabled':not preview or os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1'}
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
def register_new_series(vid, verified=None):
    if not isinstance(vid,int) and not (verified and isinstance(vid,str) and vid=='gcd:'+str(verified.get('gcd_id'))):raise ValueError('Invalid series ID')
    v=verified or new_series.candidate(vid)
    if not v or v.get("id")!=vid:raise ValueError('Series not in verified discovery feed')
    if not INDEX_LOCK.acquire(timeout=10):raise ValueError('Index is busy')
    try:
        existing=next((x for x in new_series.tracked() if x['id']==vid),None)
        if existing:return {'publisher':existing['publisher'],'series':existing['series'],'added':True}
        pub_candidates=[x.name for x in ROOT.iterdir() if x.is_dir() and not x.is_symlink() and comicvine.publisher(x.name)==comicvine.publisher(v['publisher'])]
        if len(pub_candidates)>1:raise ValueError('Publisher folder is ambiguous')
        pub=pub_candidates[0] if pub_candidates else v['publisher']
        if pathlib.Path(pub).name!=pub or not pub or pub.startswith('.') or chr(92) in pub or len(pub.encode())>190:raise ValueError('Unsafe publisher name')
        publisher_path=ROOT/pub
        if publisher_path.is_symlink():raise ValueError('Unsafe publisher folder')
        publisher_path.mkdir(exist_ok=True)
        series=new_series.folder_name(v)
        with db() as c:
            owned=[r['series'] for r in c.execute('SELECT series,start_year FROM series_stats WHERE publisher=? AND start_year=?',(pub,v['start_year'])) if comicvine.norm(comicvine.clean_series(r['series'])[0])==comicvine.norm(v['title'])]
        if len(owned)==1:return {'publisher':pub,'series':owned[0],'added':True}
        if owned:raise ValueError('Multiple existing series match')
        path=ROOT/pub/series
        if path.exists() or path.is_symlink():raise ValueError('Series folder already exists; cannot verify identity')
        if path.parent.resolve()!=path.parent or ROOT not in path.parent.parents:raise ValueError('Unsafe publisher path')
        path.mkdir()
        try:new_series.add(vid,pub,series,v)
        except Exception:path.rmdir();raise
        with sqlite3.connect(DB,timeout=10) as c:add_tracked_placeholders(c)
        new_series.note_recent_addition(pub,series)
        AUTO_WAKE.set()
        return {'publisher':pub,'series':series,'added':True}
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
        volumes=comicvine.cache_get('volume-search',normalized)
        if volumes is None:
            result=comicvine.request('search',{'resources':'volume','query':title,'limit':50,'field_list':'id,name,start_year,publisher,count_of_issues,site_detail_url'},publisher_name=publisher)
            volumes=[v for v in result.get('results',[]) if isinstance(v,dict) and comicvine.norm(v.get('name'))==normalized and isinstance(v.get('id'),int) and isinstance(v.get('publisher'),dict)]
            comicvine.cache_put('volume-search',normalized,volumes,90*86400 if volumes else 7*86400)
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
            issues=comicvine.cache_get('series-issues',str(v['id']))
            if issues is None:
                result=comicvine.request('issues',{'filter':f"volume:{v['id']},issue_number:{number}",'field_list':'id,name,issue_number,cover_date,store_date,volume,site_detail_url','limit':100},publisher_name=(v['publisher'] or {}).get('name'))
                issues=result.get('results',[])
            exact=[i for i in issues if (i.get('volume') or {}).get('id')==v['id'] and comicvine.number(i.get('issue_number'))==number and any(str(i.get(k) or '')[:4]==str(year) for k in ('store_date','cover_date'))]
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
            # Unknown totals first; then refine dated local estimates.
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

def register_local_release(item):
    # Only a unique exact GCD issue or a current series with the verified
    # preceding numbered issue in the snapshot is eligible for this fallback.
    match=gcd_local.release_count(item)
    if not match:return None
    gid=match['gcd_id'];vid='gcd:'+str(gid)
    # Never overwrite an existing CV volume or rename the user's files.
    v=dict(id=vid,gcd_id=gid,title=match['title'],publisher=match['publisher'],start_year=int(match['start_year']),release='',cover='',count=match['count'],volume=None,release_issue={k:item[k] for k in ('number','year','listed','page')})
    return register_new_series(vid,verified=v)

def match_and_add_release(page):
    item=next((i for i in source_feed()['items'] if i['page']==page),None)
    if not item:raise ValueError('Listing is no longer in the release feed.')
    if item['local']:return dict(publisher=item['local']['publisher'],series=item['local']['series'],added=True)
    if item['candidate'] and item['number']=='1':
        result=register_new_series(item['candidate']['id']);source_releases.register(page,result['publisher'],result['series']);return result
    v=(source_releases.metadata().get(page) or {}).get('value')
    if not v:
        local=register_local_release(item)
        if local:
            source_releases.register(page,local['publisher'],local['series']);return local
        try:
            v=resolve_release_volume(item)
            source_releases.save_metadata(page,'matched',v)
        except (comicvine.Temporary,OSError,sqlite3.Error,ValueError):
            # Preserve the verified source title and publisher; no invented volume ID or start date.
            target=selected_release_target(item)
            return {'publisher':target['publisher'],'series':target['series'],'added':True,'source_only':True}
    # If the authoritative lookup finds an existing volume, open it instead of duplicating.
    with db() as c:
        owned=[dict(r) for r in c.execute('SELECT publisher,series,start_year FROM series_stats WHERE start_year=?',(v['start_year'],)) if comicvine.publisher(r['publisher'])==comicvine.publisher(v['publisher']) and comicvine.norm(comicvine.clean_series(r['series'])[0])==comicvine.norm(v['title'])]
    if len(owned)==1:
        source_releases.register(page,owned[0]['publisher'],owned[0]['series']);return dict(publisher=owned[0]['publisher'],series=owned[0]['series'],added=True)
    if len(owned)>1:raise ValueError('Multiple existing folders match; no duplicate was created.')
    result=register_new_series(v['id'],verified=v)
    source_releases.register(page,result['publisher'],result['series'])
    return result

def discover_issue_details(page):
    item=next((i for i in source_feed()['items'] if i['page']==page),None)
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

def queue_selected_release(page):
    # The single-issue download is independent of volume registration.
    # Exact public listing identity is checked by the existing source verifier.
    item=next((i for i in source_feed()['items'] if i['page']==page),None)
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
    feed=source_feed()['items']
    anchors=[i for i in feed if i['page'] in pages]
    known={}
    for i in feed:
        selected=i['page'] in pages
        same_run=any(a['publisher'] and i['publisher'] and comicvine.publisher(a['publisher'])==comicvine.publisher(i['publisher']) and comicvine.norm(a['title'])==comicvine.norm(i['title']) and a['year']==i['year'] for a in anchors)
        if not selected and not same_run:continue
        n=comicvine.number(i['number'])
        if n:known[n]={'number':n,'title':'','date':time.strftime('%Y-%m-%d',time.gmtime(i['listed'])),'store_date':time.strftime('%Y-%m-%d',time.gmtime(i['listed'])),'release_year':i['year'],'source_page':i['page']}
    owned={v[3] for row in rows if (v:=comicvine.identity(row,{}))}
    missing=[v for n,v in known.items() if n not in owned]
    missing.sort(key=lambda x:float(x['number']))
    volume=comicvine.clean_series(series)[0]
    return {'state':'matched','provider':'GetComics release listings','volume':volume,'year':None,'catalog_total':len(set(known)|owned),'owned':len(owned),'owned_numbers':sorted(owned,key=float),'unknown_local':max(0,len(rows)-len(owned)),'unknown_catalog':1,'missing':missing,'number_aliases':{},'expires':int(time.time())+3600}

def series_gap_result(pub,series,rows,cached_only=False,prefer_live=False):
    tracked=new_series.tracking(pub,series)
    source_result=source_only_gaps(pub,series,rows) if not tracked else None
    if not rows and not tracked:return source_result or {'state':'unmatched','message':'Series not found'}
    if tracked and tracked.get('gcd_id'):
        result=gcd_local.registered_gaps(tracked,rows,gcd_provider.get_cache('gcd-series-recent:'+str(tracked['gcd_id'])))
        if rows and not cached_only:save_coverage(pub,series,result,rows)
        return result
    canonical=canonical_volume(pub,series,tracked)
    volume=tracked['volume'] if tracked else None
    result=comicvine.series_gaps(rows,cached_only=True,volume=volume)
    if result.get('state')=='matched':
        if rows and not cached_only:save_coverage(pub,series,result,rows)
        return result
    alternate=None
    if canonical:
        try:
            live_gcd=gcd_provider.gaps(canonical,rows,cached_only=True)
            if live_gcd and live_gcd.get('state')=='matched':alternate=live_gcd
        except (gcd_provider.Temporary,OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if alternate is None:
        try:alternate=gcd_local.gaps(pub,series,rows,canonical)
        except (OSError,ValueError,sqlite3.Error,KeyError,TypeError):pass
    if alternate is not None and (not prefer_live or cached_only):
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
    if result.get('state')!='matched' and source_result is not None:result=source_result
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
            if result.get('unknown_local') or result.get('unknown_catalog') or not result.get('catalog_total'):tag='unchecked'
            checked_at=max(0,result.get('expires',now+86400)-86400)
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
            if gcd_local.ready() and OFFLINE_STATE['running']:
                SCAN_STATE.update(state='offline',current=None,next_at=int(time.time())+30);time.sleep(30);continue
            if not comicvine.KEY.is_file():
                SCAN_STATE.update(state='unconfigured',current=None,next_at=None);time.sleep(300);continue
            with comicvine.connection() as c:
                calls=c.execute('SELECT count(*) FROM calls WHERE at>?',(int(time.time())-3600,)).fetchone()[0]
            if calls>=SCAN_BACKGROUND_LIMIT or comicvine.cache_get('provider','pause'):
                SCAN_STATE.update(state='rate_limit',current=None,next_at=int(time.time())+60);time.sleep(60);continue
            with db() as c:
                c.execute('ATTACH DATABASE ? AS cov',('file:'+str(COVERAGE_DB)+'?mode=ro',))
                x=c.execute("""SELECT s.publisher,s.series,s.signature,s.file_count FROM series_stats s
                    LEFT JOIN cov.attempts a ON a.publisher=s.publisher AND a.series=s.series AND a.signature=s.signature
                    WHERE """+SCAN_WHERE+""" AND (a.state IS NULL OR a.retry_after<=?)
                    ORDER BY CASE WHEN a.state IS NULL THEN 0 ELSE 1 END, s.year DESC, s.file_count ASC, s.series COLLATE NOCASE LIMIT 1""",(int(time.time()),)).fetchone()
                if x:
                    pub=x['publisher'];series=x['series']
                    rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,series))]
            if not x:
                SCAN_STATE.update(state='caught_up',current=None,next_at=int(time.time())+300);time.sleep(300);continue
            SCAN_STATE.update(state='checking',current=series,next_at=None)
            result={'state':'too_large'} if len(rows)>2000 else comicvine.series_gaps(rows)
            if rows:save_coverage(pub,series,result,rows)
            SCAN_STATE.update(state='waiting',current=series,next_at=int(time.time())+delay)
        except Exception:
            logging.exception('Background coverage check failed');delay=300;SCAN_STATE.update(state='retry',current=None,next_at=int(time.time())+delay)
        time.sleep(delay)
def remember_cached_coverage():
    try:
        with comicvine.connection() as cv:
            keys={r[0] for r in cv.execute("SELECT key FROM cached WHERE kind='volume-search' AND expires>?",(int(time.time()),))}
        with db() as c:
            series=[(r['publisher'],r['series']) for r in c.execute('SELECT publisher,series FROM series_stats')]
            for pub,s in series:
                if comicvine.norm(comicvine.clean_series(s)[0]) not in keys:continue
                rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 2001',(pub,s))]
                if rows and len(rows)<=2000:save_coverage(pub,s,comicvine.series_gaps(rows,cached_only=True),rows)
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
        rows=[];total=0;errors=[]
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
        for key,value in [('total',total),('indexed_at',int(time.time()))]:c.execute('INSERT INTO summary VALUES (?,?)',(key,str(value)))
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
        text=bounded(['7z','l','-slt','-ba','--',path],16*1024*1024,20).decode('utf8','replace')
        pages=[]
        for block in re.split(r'\r?\n\r?\n',text):
            kv=dict(line.split(' = ',1) for line in block.splitlines() if ' = ' in line)
            name=kv.get('Path','');n=kv.get('Size','')
            if image_name(name) and kv.get('Folder')!='+' and kv.get('Encrypted')!='+' and n.isdigit() and 0<int(n)<=MAX_PAGE:
                if int(n)<=4096:
                    try:
                        cmd=[sys.executable,str(BASE/'rar-read.py'),path,name] if p.suffix.lower()=='.cbr' else ['7z','x','-so','-spd','-y','--',path,name]
                        if mislabeled_comicinfo(bounded(cmd,4096,20)):continue
                    except (OSError,ValueError,KeyError,TimeoutError):pass
                pages.append((name,int(n)))
        pages.sort(key=lambda x:natural(x[0]));kind='7z'
    if not pages or len(pages)>10000:raise ValueError('No readable image pages')
    return kind,tuple(pages)

def get_manifest(p):
    st=p.stat();return manifest(str(p),st.st_mtime_ns,st.st_size)

def render(p,n,thumb=False):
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
            if p.suffix.lower()=='.cbr':data=bounded([sys.executable,str(BASE/'rar-read.py'),str(p),member],MAX_PAGE,35)
            else:data=bounded(['7z','x','-so','-spd','-y','--',str(p),member],MAX_PAGE,35)
    if len(data)>MAX_PAGE:raise ValueError('Page exceeds safe size')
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
            listing=bounded(['7z','l','-slt','-ba','--',path],16*1024*1024,20).decode('utf8','replace')
            for block in re.split(r'\r?\n\r?\n',listing):
                kv=dict(line.split(' = ',1) for line in block.splitlines() if ' = ' in line)
                name=kv.get('Path','');n=kv.get('Size','')
                if is_comicinfo(name) and kv.get('Folder')!='+' and kv.get('Encrypted')!='+' and n.isdigit() and 0<int(n)<=XML_LIMIT:
                    cmd=[sys.executable,str(BASE/'rar-read.py'),path,name] if p.suffix.lower()=='.cbr' else ['7z','x','-so','-spd','-y','--',path,name]
                    data=bounded(cmd,XML_LIMIT,20);break
        if not data or len(data)>XML_LIMIT:return {}
        # Reject DTD/entity declarations, including UTF-16 encoded input.
        if re.search(br'<!\s*(?:DOCTYPE|ENTITY)\b',data.replace(b'\0',b''),re.I):return {}
        root=ET.fromstring(data)
        fields={'Title':'issue_title','Summary':'summary','Number':'issue_number','Writer':'writer','Penciller':'penciller','Inker':'inker','Colorist':'colorist','CoverArtist':'cover_artist','Month':'month','Year':'year','Day':'day','Genre':'genre','Series':'series','Volume':'volume'}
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
def index_loop():
    manual=os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1'
    next_cleanup=0
    while True:
        now=time.time()
        if manual:
            requested=INDEX_WAKE.is_set()
            INDEX_WAKE.clear()
            changed=downloads.OUT.is_dir() and (not DB.exists() or downloads.OUT.stat().st_mtime>DB.stat().st_mtime)
            if requested or changed or not DB.exists() or now-DB.stat().st_mtime>21600:make_index()
            if now>=next_cleanup:cleanup_cache();next_cleanup=now+600
            INDEX_WAKE.wait(3)
        else:
            if not DB.exists() or now-DB.stat().st_mtime>21600:make_index()
            cleanup_cache();time.sleep(600)


def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def file_into_series(src,target):
    pub=target.get('publisher');series=target.get('series');num=target.get('number');year=target.get('year')
    if not all(isinstance(x,str) and x for x in (pub,series,num,year)) or not re.fullmatch(r'(?:18|19|20)\d{2}',year) or comicvine.number(num)!=num:
        raise ValueError('Invalid series identity')
    if any(pathlib.Path(x).name!=x or x.startswith('.') or '/' in x or chr(92) in x for x in (pub,series)):
        raise ValueError('Invalid series path')
    if src.is_symlink() or not src.is_file() or src.resolve().parent!=downloads.OUT.resolve():raise ValueError('Staged file unavailable')
    destdir=ROOT/pub/series
    if not destdir.is_dir() or destdir.resolve()!=destdir or ROOT not in destdir.resolve().parents:raise ValueError('Series folder unavailable or unsafe')
    downloads.check_file(src,src.name)
    st=src.stat();local=embedded_metadata(str(src),st.st_mtime_ns,st.st_size)
    n=comicvine.number(local.get('issue_number'))
    if n and n!=num:raise ValueError('Embedded issue number does not match')
    if local.get('publisher') and comicvine.publisher(local['publisher'])!=comicvine.publisher(pub):raise ValueError('Embedded publisher does not match')
    embedded_series=re.sub(r'\s*\(of\s+\d{1,4}\)\s*$','',local.get('series') or '',flags=re.I)
    if embedded_series and not getcomics.title_equivalent(comicvine.clean_series(embedded_series)[0],comicvine.clean_series(series)[0]):raise ValueError('Embedded series does not match')
    base=re.sub(r'\s*\((?:18|19|20)\d{2}(?:\s*[-–]\s*(?:18|19|20)\d{2})?\)\s*$','',series).strip()
    filename=f'{base} Issue {num.zfill(3)} ({year}){src.suffix.lower()}'
    if len(filename.encode('utf8'))>240:raise ValueError('Series filename is too long')
    dest=destdir/filename
    if not INDEX_LOCK.acquire(timeout=60):raise ValueError('Index is busy; staged file retained')
    own=None
    try:
        with db() as c:
            rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
        if not rows and not new_series.tracking(pub,series):
            page=target.get('release_page')
            item=next((i for i in source_releases.read()['items'] if i['page']==page),None)
            registered=source_releases.registrations().get(page)
            if not item or tuple(registered or ())!=(pub,series) or comicvine.number(item['number'])!=num or str(item['year'])!=year:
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
            cur=c.execute('INSERT INTO comics VALUES (?,?,?,?,?,?,?)',(ident,rel,pub,series,dest.stem,int(year),dest.suffix[1:].upper()))
            c.execute('INSERT INTO search(rowid,title,series,publisher) VALUES (?,?,?,?)',(cur.lastrowid,dest.stem,series,pub))
            c.execute("UPDATE summary SET value=CAST(value AS INTEGER)+1 WHERE key='total'")
            refresh_series_stats(c,pub,series)
            c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
        own=None
        try:
            with db() as c:updated=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 2001',(pub,series))]
            if updated and len(updated)<=2000:save_coverage(pub,series,comicvine.series_gaps(updated,cached_only=True),updated)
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

downloads.FILE_HANDLER=file_into_series
if os.environ.get("COMICS_MANUAL_ONLY",os.environ.get("COMICS_TEST_MANUAL_ONLY"))=="1":downloads.INBOX_COMPLETE_HANDLER=INDEX_WAKE.set

def missing_context(pub,series,num,origin='manual'):
    if not pub or not series or not comicvine.number(num):raise ValueError('Select a numbered issue')
    tracked=new_series.tracked_entry(pub,series)
    if origin=='automatic' and not new_series.is_followed(pub,series):return None,None,{'state':'unmatched','message':'Series unfollowed'}
    if origin=='automatic' and tracked and not tracked['backfill']:
        gaps=follow_recent_gaps(tracked)
    else:
        with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
        if len(rows)>10000:raise ValueError('Series too large')
        gaps=series_gap_result(pub,series,rows)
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
def auto_download_pass():
    # Explicit follows only; use a bounded daily metadata window for large ongoing runs.
    now=int(time.time())
    for item in new_series.auto_candidates(now):
        pub,series=item['publisher'],item['series'];vid=item['id']
        with comicvine.connection() as c:used=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
        if used>=58 and not item['value'].get('gcd_id'):continue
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
def download_status(pub=None,series=None):
    jobs=downloads.list_jobs()
    now=time.time();pause=getcomics.pause_until()
    if pause>now:waiting_reason=getcomics.pause_message()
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
def cv_available(limit):
    now=int(time.time())
    with comicvine.connection() as c:calls=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
    return calls<limit and not comicvine.cache_get('provider','pause')
def enqueue_page_lookup(pub,series,priority=1):
    now=int(time.time());key=(pub,series)
    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
        old=c.execute('SELECT retry_after FROM page_lookup_retry WHERE publisher=? AND series=?',key).fetchone()
        next_at=max(now,old[0] if old else now)
        c.execute("""INSERT INTO page_lookup_queue VALUES (?,?,?,?,?)
          ON CONFLICT(publisher,series) DO UPDATE SET priority=max(page_lookup_queue.priority,excluded.priority)""",(*key,now,next_at,priority))
    PAGE_LOOKUP_WAKE.set()
    return True
def canonical_volume(pub,series,tracked=None):
    if tracked:return tracked['volume']
    title,year=comicvine.clean_series(series)
    vs=comicvine.cache_get('volume-search',comicvine.norm(title)) or []
    candidates=[v for v in vs if comicvine.publisher(v['publisher']['name'])==comicvine.publisher(pub) and (not year or str(v.get('start_year'))==str(year))]
    if len(candidates)==1:return candidates[0]
    if not candidates:return None
    with db() as c:rows=[dict(r) for r in c.execute('SELECT * FROM comics WHERE publisher=? AND series=?',(pub,series))]
    return comicvine.resolve_owned_volume(rows,candidates,cached_only=True)

def page_lookup_loop():
    global PAGE_LOOKUP_ACTIVE
    next_followed=0
    while True:
        try:
            now=int(time.time())
            if now>=next_followed and os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))!='1':
                for item in new_series.tracked():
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
            for item in due:
                pub,series=item['publisher'],item['series'];key=(pub,series)
                tracked=new_series.tracking(pub,series)
                if tracked and tracked.get('gcd_id'):
                    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:c.execute('DELETE FROM page_lookup_queue WHERE publisher=? AND series=?',key)
                    continue
                v=canonical_volume(pub,series,tracked)
                if v and comicvine.cache_get("series-issues",str(v["id"])) is not None:
                    with sqlite3.connect(COVERAGE_DB,timeout=3) as c:c.execute("DELETE FROM page_lookup_queue WHERE publisher=? AND series=?",key)
                    continue
                cv_ok=cv_available(comicvine.HOUR_LIMIT if item['priority'] else SCAN_BACKGROUND_LIMIT)
                gcd_ok=bool(v) and gcd_provider.available()
                if not cv_ok and not gcd_ok:continue
                result={};PAGE_LOOKUP_ACTIVE=key
                try:
                    with db() as c:rows=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',key)]
                    if len(rows)>10000:result={'state':'too_large'}
                    elif cv_ok:result=series_gap_result(pub,series,rows,prefer_live=True)
                    elif v:
                        result=gcd_provider.gaps(v,rows) or {'state':'temporary'}
                        if rows:save_coverage(pub,series,result,rows)
                except Exception:logging.exception('Queued series metadata failed')
                finally:PAGE_LOOKUP_ACTIVE=None
                state=result.get('state')
                with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                    if state in ('matched','unmatched','checking','too_large'):
                        c.execute('DELETE FROM page_lookup_queue WHERE publisher=? AND series=?',key)
                        c.execute('INSERT OR REPLACE INTO page_lookup_retry VALUES (?,?,?)',(*key,now+(86400 if state in ('matched','unmatched') else 1800)))
                    else:
                        c.execute('UPDATE page_lookup_queue SET next_at=? WHERE publisher=? AND series=?',(now+300,*key))
                break
        except Exception:logging.exception('Persistent metadata queue deferred')
        PAGE_LOOKUP_WAKE.wait(15);PAGE_LOOKUP_WAKE.clear()

def series_overview(pub,series):
    if not pub or not series:raise ValueError('Select a series')
    with db() as c:
        stat=c.execute('SELECT file_count,cover_id,start_year FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
        local=[dict(r) for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=? LIMIT 10001',(pub,series))]
    tracked=new_series.tracking(pub,series)
    if not stat and not tracked:raise KeyError()
    if len(local)>10000:raise ValueError('Series too large')
    r=series_gap_result(pub,series,local,cached_only=True)
    if r.get('state') in ('unchecked','temporary','too_large') or (r.get('state')=='matched' and r.get('provider') not in (None,'Comic Vine') and comicvine.KEY.is_file()):
        if enqueue_page_lookup(pub,series):
            if r.get('state')=='matched':r['metadata_refreshing']=True;r['waiting']=PAGE_LOOKUP_ACTIVE!=(pub,series)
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
    checks={x['number']:x for x in new_series.source_checks(pub,series)}
    for job in reversed(downloads.list_jobs()):
        if same_target(job,pub,series) and job['status'] in ('unmatched','ambiguous','unavailable','temporary'):
            num=job['target']['number']
            if num not in checks or checks[num]['checked_at']<job['created']:
                checks[num]={'number':num,'state':job['status'],'checked_at':job['created'],'message':job.get('error')}
    ordered=sorted(numbered.values(),key=lambda x:float(x['number']))+sorted(extras,key=lambda x:x['title'].casefold())
    return {'publisher':pub,'series':series,'year':stat['start_year'] if stat else tracked['start_year'],'cover_id':stat['cover_id'] if stat else '', 'cover_url':(tracked.get('cover') if tracked else None) or source_series_cover(pub,series),'file_count':len(local),'local_numbered':sum(bool(x['files']) for x in numbered.values()),'known_count':len(numbered),'known_missing':sum(not x['files'] for x in numbered.values()),'metadata':{k:v for k,v in r.items() if k!='missing'},'issues':ordered,'checks':list(checks.values()),'follows':new_series.is_followed(pub,series)}

HISTORY_VISIBILITY=DATA/'download-history-visibility.json'
HISTORY_VISIBILITY_LOCK=threading.Lock()
def history_visibility():
    try:
        d=json.loads(HISTORY_VISIBILITY.read_text())
        return {'cleared_at':float(d.get('cleared_at') or 0),'failed_cleared_at':float(d.get('failed_cleared_at') or 0)}
    except (OSError,ValueError,TypeError,AttributeError):return {'cleared_at':0,'failed_cleared_at':0}
def clear_history_view(kind='filed'):
    if kind not in ('filed','failed'):raise ValueError('Invalid history category')
    with HISTORY_VISIBILITY_LOCK:
        state=history_visibility()
        state['failed_cleared_at' if kind=='failed' else 'cleared_at']=time.time()
        with tempfile.NamedTemporaryFile('w',dir=DATA,delete=False) as f:
            json.dump(state,f);f.flush();os.fsync(f.fileno());p=f.name
        os.replace(p,HISTORY_VISIBILITY)
    return state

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
        self.send_header('X-Frame-Options','DENY');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data: https://comicvine.gamespot.com https://comicvine1.cbsistatic.com https://comicvine2.cbsistatic.com https://getcomics.org; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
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
            if self.headers.get('Origin')!=f'http://{self.server.server_address[0]}:{PORT}' or self.headers.get('Content-Type','').split(';')[0]!='application/json':
                return self.j({'error':'Invalid request origin'},403)
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=8192:return self.j({'error':'Invalid request'},400)
            d=json.loads(self.rfile.read(n))
            if setup_auth.ENABLED and self.path.startswith('/api/setup/'):return setup_auth.action(self,self.path,d)
            if not setup_auth.authenticated(self):return self.j({'error':'Sign in required.'},401)
            if self.path=='/api/health/rescan':
                try:return self.j(library_health.rescan(),202)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/following/unfollow':
                return self.j({'followed':new_series.set_followed(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400],False)})
            if self.path=='/api/following':
                try:return self.j(follow_existing_series(str(d.get('publisher',''))[:300],str(d.get('series',''))[:400]),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/settings/auto-backfill':
                try:return self.j(new_series.set_backfill(d.get('enabled')))
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/new-series/add':
                try:return self.j(register_new_series(d.get('id')),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/downloads/history/clear':
                try:return self.j(clear_history_view(d.get('kind','filed')))
                except ValueError as e:return self.j({'error':str(e)},400)
            if self.path=='/api/downloads':return self.j(downloads.enqueue(d.get('url'),d.get('filename')),201)
            if self.path=='/api/series/metadata-refresh':
                pub,series=str(d.get('publisher',''))[:300],str(d.get('series',''))[:400]
                with db() as c:known=c.execute('SELECT 1 FROM series_stats WHERE publisher=? AND series=?',(pub,series)).fetchone()
                if not known:return self.j({'error':'Series not found.'},404)
                with sqlite3.connect(COVERAGE_DB,timeout=3) as c:
                    c.execute('DELETE FROM page_lookup_retry WHERE publisher=? AND series=?',(pub,series))
                    c.execute('UPDATE page_lookup_queue SET next_at=?,priority=1 WHERE publisher=? AND series=?',(int(time.time()),pub,series))
                enqueue_page_lookup(pub,series)
                return self.j({'message':'Comic Vine metadata lookup queued.'},202)
            if self.path=='/api/source-releases/match-add':
                try:return self.j(match_and_add_release(str(d.get('page',''))[:500]),201)
                except ValueError as e:return self.j({'error':str(e)},422)
            if self.path=='/api/source-releases/download':
                try:result,status=queue_selected_release(str(d.get('page',''))[:500])
                except ValueError as e:return self.j({'error':str(e)[:180]},422)
                return self.j(result,status)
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

            if self.path=='/api/downloads/cancel-clear':
                with BULK_MUTATION_LOCK,SOURCE_QUEUE_LOCK:
                    cancelled_checks=new_series.bulk_cancel_all()
                    cancelled=downloads.cancel_clear_queue()
                return self.j({'cancelled':cancelled,'cancelled_checks':cancelled_checks})
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/(pause|resume)',self.path)
            if m:return self.j(downloads.pause(m[1]) if m[2]=='pause' else downloads.resume(m[1]))
            m=re.fullmatch(r'/api/downloads/([a-f0-9]{32})/cancel',self.path)
            if m:return self.j(downloads.cancel(m[1]))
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
            m=re.fullmatch(r'/api/source-releases/cover/([a-f0-9]{32})\.webp',path)
            if m:
                asset=discover_cv_covers.DIR/(m[1]+'.webp')
                return self.send_data(200,asset.read_bytes(),'image/webp','private, max-age=86400')
            if path=='/api/source-releases/details':return self.j(discover_issue_details(get('page')))
            if path=='/api/downloads/queue':return self.j(downloads.queue_usage())
            if path=='/api/downloads':
                pub,series=get('publisher')[:300],get('series')[:400]
                return self.j({'jobs':download_status(pub,series),'checks':new_series.source_checks(pub,series)} if pub and series else {'jobs':download_status(),'history_cleared_at':history_visibility()['cleared_at'],'failed_history_cleared_at':history_visibility()['failed_cleared_at']})
            if path=='/api/completion':return self.j(completion_list(get('q')[:160],get('sort'),max(1,int(get('page','1')))))
            if path=='/api/completion/detail':return self.j(completion_detail(get('publisher')[:300],get('series')[:400]))
            if path=='/api/series/overview':return self.j(series_overview(get('publisher')[:300],get('series')[:400]))
            if path=='/api/following':return self.j({'items':following_summary()})
            if path=='/api/settings':return self.j(new_series.settings())
            if path=='/api/new-series':return self.j(discovery_list())
            if path=='/api/source-releases':return self.j(source_feed())
            if path=='/api/coverage/status':return self.j(scan_status())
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
                for item in items:
                    if not item['id']:
                        tracked=new_series.tracking(item['publisher'],item['series'])
                        if tracked:item['cover_url']=tracked['cover'] or source_series_cover(item['publisher'],item['series']);item['coverage']='missing';item['missing']=tracked['count']
                        else:item['cover_url']=source_series_cover(item['publisher'],item['series'])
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
    if not DB.exists():make_index()
    if DB.exists():remember_cached_coverage()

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
    if DB.exists() and os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))=='1':reconcile_test_inbox()
    threading.Thread(target=index_loop,daemon=True).start()
    threading.Thread(target=offline_scan_loop,daemon=True,name='gcd-offline-coverage').start()
    threading.Thread(target=gcd_scan_loop,daemon=True,name='gcd-metadata').start()
    threading.Thread(target=large_scan_loop,daemon=True,name='large-series-metadata').start()
    threading.Thread(target=page_lookup_loop,daemon=True,name='series-page-metadata').start()
    if os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY'))!='1':
        threading.Thread(target=scan_loop,daemon=True,name='comicvine-coverage').start()
        threading.Thread(target=discovery_loop,daemon=True,name='new-series-discovery').start()
        threading.Thread(target=test_source_feed_loop,daemon=True,name='getcomics-releases').start()
        threading.Thread(target=source_link_loop,daemon=True,name='getcomics-listing-checks').start()
        threading.Thread(target=source_metadata_loop,daemon=True,name='release-series-counts').start()
        threading.Thread(target=auto_download_loop,daemon=True,name='new-series-auto-download').start()
    else:
        threading.Thread(target=test_source_feed_loop,daemon=True,name='test-feed-twice-daily').start()
    threading.Thread(target=discover_cv_covers.loop,args=(source_feed,resolve_release_volume),daemon=True,name='discover-cv-covers').start()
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
