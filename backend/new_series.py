"""Metadata-only discovery. Registering a series never downloads an issue."""
import datetime as dt
import json, pathlib, re, sqlite3, time, unicodedata, urllib.parse
import comicvine as cv
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'
DB=DATA/'new-series.sqlite3'
# Known English-market imprints only. Comic Vine lacks an edition-language field:
# do not include publishers outside this explicit, conservative scope.
ENGLISH={'ignitionpress','marvel','dccomics','image','darkhorsecomics','dynamiteentertainment','boomstudios','idwpublishing','archiecomics','titancomics','valiantentertainment','valiant','onipress','ahoycomics','madcavestudios','dstlry','vaultcomics','scoutcomics','aftershockcomics','ablaze','humanoids','zenescopeentertainment','fantagraphics','blackmaskstudios','comixology','rocketshipentertainment','americanmythologyproductions','cloverpress','massivepublishing','bloodmooncomics','badideacomics','badidea','magmacomix','opuscomics','alienbooks','keenspot','silverlinecomics','darkplanetcomics'}
NON_ENGLISH=re.compile(r'(?i)\b(?:spanish|español|castellano|portugu[eê]s|brazilian|french|français|german|deutsch|italian|italiano|japanese|russian|polish|dutch|korean|chinese|turkish|swedish|norwegian|danish|finnish|hindi)\s+(?:edition|version|translation)|\b(?:edici[oó]n|ediç[aã]o|édition|ausgabe|edizione)\b')
EXCLUDED=re.compile(r'(?i)\b(?:facsimile|omnibus|compendium|trade paperback|deluxe edition|complete collection|ashcan|preview)\b')
COVER_HOSTS={'comicvine.gamespot.com','comicvine1.cbsistatic.com','comicvine2.cbsistatic.com'}
def conn():
    c=sqlite3.connect(DB,timeout=10);c.row_factory=sqlite3.Row
    c.executescript("""CREATE TABLE IF NOT EXISTS feed(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS added(id INTEGER PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(publisher,series));
        CREATE TABLE IF NOT EXISTS gcd_added(id INTEGER PRIMARY KEY,publisher TEXT NOT NULL,series TEXT NOT NULL,value TEXT NOT NULL,followed_on TEXT NOT NULL,backfill INTEGER NOT NULL DEFAULT 0,next_at INTEGER NOT NULL,UNIQUE(publisher,series));
        CREATE TABLE IF NOT EXISTS unfollowed(publisher TEXT NOT NULL,series TEXT NOT NULL,PRIMARY KEY(publisher,series));
        CREATE TABLE IF NOT EXISTS series_recent(publisher TEXT NOT NULL,series TEXT NOT NULL,added_at REAL NOT NULL,PRIMARY KEY(publisher,series));
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS auto_volume(id INTEGER PRIMARY KEY,next_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS bulk_requests(publisher TEXT NOT NULL,series TEXT NOT NULL,number TEXT NOT NULL,requested REAL NOT NULL,status TEXT NOT NULL,message TEXT,PRIMARY KEY(publisher,series,number));CREATE TABLE IF NOT EXISTS source_checks(publisher TEXT NOT NULL,series TEXT NOT NULL,number TEXT NOT NULL,state TEXT NOT NULL,checked_at REAL NOT NULL,message TEXT,page TEXT,direct TEXT,filename TEXT,PRIMARY KEY(publisher,series,number));""")
    cols={r[1] for r in c.execute('PRAGMA table_info(added)')}
    bulk_cols={r[1] for r in c.execute('PRAGMA table_info(bulk_requests)')}
    if 'followed_on' not in cols or 'backfill' not in cols or 'origin' not in bulk_cols:
        with c:
            c.execute('BEGIN IMMEDIATE')
            cols={r[1] for r in c.execute('PRAGMA table_info(added)')}
            if 'followed_on' not in cols:
                c.execute("ALTER TABLE added ADD COLUMN followed_on TEXT NOT NULL DEFAULT ''")
                c.execute('UPDATE added SET followed_on=? WHERE followed_on=?',(dt.date.today().isoformat(),''))
            if 'backfill' not in cols:c.execute('ALTER TABLE added ADD COLUMN backfill INTEGER NOT NULL DEFAULT 0')
            if 'origin' not in {r[1] for r in c.execute('PRAGMA table_info(bulk_requests)')}:c.execute("ALTER TABLE bulk_requests ADD COLUMN origin TEXT NOT NULL DEFAULT 'batch'")
    return c
def safe_cover(value):
    if not isinstance(value,str):return ''
    u=urllib.parse.urlsplit(value)
    return value if u.scheme=='https' and u.netloc in COVER_HOSTS and not u.query and not u.fragment else ''
def date(s):
    try:return dt.date.fromisoformat(str(s))
    except (ValueError,TypeError):return None
def eligible(v):
    name=str(v.get('name') or '')
    pub=v.get('publisher') or {}
    if not name or len(name)>150 or cv.publisher(pub.get('name')) not in ENGLISH:return False
    if NON_ENGLISH.search(name) or EXCLUDED.search(name):return False
    if any(c.isalpha() and 'LATIN' not in unicodedata.name(c,'') for c in name):return False
    return True
def refresh():
    # Real store dates (not cover month) establish the release window.
    today=dt.date.today();first=today-dt.timedelta(days=90);last=today+dt.timedelta(days=90)
    cover_end=last+dt.timedelta(days=60)
    issues=[];offset=0
    for _ in range(10):
        r=cv.request('issues',{'filter':f'cover_date:{first}|{cover_end},issue_number:1','field_list':'id,name,issue_number,cover_date,store_date,volume,image,site_detail_url','limit':100,'offset':offset,'sort':'cover_date:desc'})
        batch=r.get('results',[]);total=int(r.get('number_of_total_results',0))
        if not isinstance(batch,list) or (not batch and offset<total):raise cv.Temporary('Incomplete release list')
        issues.extend(batch);offset+=len(batch)
        if offset>=total:break
    else:raise cv.Temporary('Release list exceeded safety limit')
    candidates={}
    for i in issues:
        v=i.get('volume') or {};vid=v.get('id');store=date(i.get('store_date'))
        if isinstance(vid,int) and cv.number(i.get('issue_number'))=='1' and store and first<=store<=last:
            candidates[vid]=i
    volumes={}
    ids=list(candidates)
    for offset in range(0,len(ids),100):
        batch=ids[offset:offset+100]
        r=cv.request('volumes',{'filter':'id:'+'|'.join(map(str,batch)),'field_list':'id,name,start_year,publisher,count_of_issues,first_issue,site_detail_url','limit':100})
        for v in r.get('results',[]):
            if v.get('id') in batch:volumes[v['id']]=v
        if any(i not in volumes for i in batch):raise cv.Temporary('Incomplete volume lookup')
    feed=[]
    for vid,v in volumes.items():
        i=candidates[vid]
        if not eligible(v) or (v.get('first_issue') or {}).get('id')!=i.get('id'):continue
        year=str(v.get('start_year') or '')
        if not re.fullmatch(r'20\d{2}',year):continue
        image=i.get('image') or {}
        cover=safe_cover(image.get('medium_url') or image.get('small_url') or '')
        value=dict(id=vid,title=v['name'],publisher=v['publisher']['name'],start_year=int(year),release=i['store_date'],cover=cover,count=int(v.get('count_of_issues') or 0),volume=v)
        feed.append((vid,json.dumps(value,ensure_ascii=False)))
        # An exact first issue and volume count of one are complete metadata;
        # avoid spending another provider request for that registered series.
        if value['count']==1 and cv.cache_get('series-issues',str(vid)) is None:
            issue={k:i.get(k) for k in ('id','name','issue_number','cover_date','store_date','volume','site_detail_url')}
            cv.cache_put('series-issues',str(vid),[issue],86400)
    with conn() as c:
        c.execute('DELETE FROM feed')
        c.executemany('INSERT INTO feed VALUES (?,?)',feed)
        c.execute("INSERT OR REPLACE INTO meta VALUES ('updated',?)",(str(int(time.time())),))
    return len(feed)
def last_updated():
    with conn() as c:
        r=c.execute("SELECT value FROM meta WHERE key='updated'").fetchone()
    return int(r[0]) if r else 0
def feed():
    with conn() as c:return [json.loads(r[0]) for r in c.execute('SELECT value FROM feed')]
def candidate(id):
    with conn() as c:
        r=c.execute('SELECT value FROM feed WHERE id=?',(id,)).fetchone()
    return json.loads(r[0]) if r else None
def gcd_row(r):return dict(r)|{'id':'gcd:'+str(r['id']),'value':json.loads(r['value'])}
def tracked():
    with conn() as c:return [dict(r)|{'value':json.loads(r['value'])} for r in c.execute('SELECT * FROM added')]+[gcd_row(r) for r in c.execute('SELECT * FROM gcd_added')]
def tracking(pub,series):
    item=tracked_entry(pub,series)
    return item['value'] if item else None
def settings():
    with conn() as c:
        r=c.execute("SELECT value FROM meta WHERE key='auto_backfill'").fetchone()
    return {'auto_backfill':bool(r and r[0]=='1')}
def set_backfill(enabled):
    if type(enabled) is not bool:raise ValueError('Choose on or off')
    with conn() as c:c.execute("INSERT OR REPLACE INTO meta VALUES ('auto_backfill',?)",('1' if enabled else '0',))
    return settings()
def add(id,pub,series,value,backfill=None,followed=True):
    # Register metadata separately from the subscription. Bundle imports
    # opt out atomically, so no automatic backfill can race registration.
    enabled=bool(followed) and (settings()['auto_backfill'] if backfill is None else bool(backfill))
    with conn() as c:
        if isinstance(id,str) and id.startswith('gcd:'):
            c.execute('INSERT INTO gcd_added VALUES (?,?,?,?,?,?,?)',(int(id[4:]),pub,series,json.dumps(value,ensure_ascii=False),dt.date.today().isoformat(),int(enabled),int(time.time())+(0 if enabled else 86400)))
        else:
            c.execute('INSERT INTO added(id,publisher,series,value,followed_on,backfill) VALUES (?,?,?,?,?,?)',(id,pub,series,json.dumps(value,ensure_ascii=False),dt.date.today().isoformat(),int(enabled)))
            c.execute('INSERT OR REPLACE INTO auto_volume VALUES (?,?)',(id,int(time.time())+(0 if enabled else 86400)))
        if not followed:c.execute('INSERT OR IGNORE INTO unfollowed VALUES (?,?)',(pub,series))

def folder_name(v):
    s=re.sub(r'[:/\\|<>?*"\x00-\x1f]+',' - ',v['title'])
    s=re.sub(r'\s+',' ',s).strip(' .-')
    if not s or s.startswith('.') or len(s.encode())>190:raise ValueError('Unsupported series folder name')
    return f"{s} ({v['start_year']})"

def auto_candidates(now,limit=8):
    # Join only the explicitly added register, never the full discovery feed.
    with conn() as c:
        rows=c.execute('SELECT a.* FROM added a LEFT JOIN auto_volume x ON x.id=a.id WHERE COALESCE(x.next_at,0)<=? AND NOT EXISTS(SELECT 1 FROM unfollowed u WHERE u.publisher=a.publisher AND u.series=a.series) ORDER BY COALESCE(x.next_at,0),a.id LIMIT ?',(now,limit))
        values=[dict(r)|{'value':json.loads(r['value'])} for r in rows]
        local=[gcd_row(r) for r in c.execute('SELECT * FROM gcd_added a WHERE next_at<=? AND NOT EXISTS(SELECT 1 FROM unfollowed u WHERE u.publisher=a.publisher AND u.series=a.series) ORDER BY next_at,id LIMIT ?',(now,limit))]
        return local+values
def auto_next(id,seconds):
    with conn() as c:
        if isinstance(id,str) and id.startswith('gcd:'):c.execute('UPDATE gcd_added SET next_at=? WHERE id=?',(int(time.time())+seconds,int(id[4:])))
        else:c.execute('INSERT OR REPLACE INTO auto_volume VALUES (?,?)',(id,int(time.time())+seconds))

def bulk_add(pub,series,numbers,origin="batch"):
    now=time.time();count=0
    with conn() as c:
        for num in numbers:
            old=c.execute('SELECT status FROM bulk_requests WHERE publisher=? AND series=? AND number=?',(pub,series,num)).fetchone()
            if old and old[0] in ('pending','checking'):continue
            c.execute('INSERT OR REPLACE INTO bulk_requests(publisher,series,number,requested,status,message,origin) VALUES (?,?,?,?,?,?,?)',(pub,series,num,now,'pending',None,origin));count+=1
    return count
def bulk_pending(limit=3):
    with conn() as c:return [dict(r) for r in c.execute("SELECT * FROM bulk_requests WHERE status='pending' ORDER BY requested,CAST(number AS REAL) LIMIT ?",(limit,))]
def bulk_set(pub,series,num,status,message=None):
    with conn() as c:c.execute('UPDATE bulk_requests SET status=?,message=? WHERE publisher=? AND series=? AND number=?',(status,message,pub,series,num))
def bulk_cancel_all():
    with conn() as c:
        return c.execute("UPDATE bulk_requests SET status='cancelled',message=NULL WHERE status IN ('pending','checking')").rowcount
def bulk_resume():
    with conn() as c:c.execute("UPDATE bulk_requests SET status='pending' WHERE status='checking'")
def bulk_status(pub=None,series=None):
    sql="SELECT * FROM bulk_requests WHERE status IN ('pending','checking','failed')";args=()
    if pub is not None and series is not None:sql+=' AND publisher=? AND series=?';args=(pub,series)
    with conn() as c:return [dict(r) for r in c.execute(sql,args)]

def following():
    with conn() as c:
        rows=c.execute('SELECT a.*,x.next_at FROM added a LEFT JOIN auto_volume x ON x.id=a.id WHERE NOT EXISTS(SELECT 1 FROM unfollowed u WHERE u.publisher=a.publisher AND u.series=a.series) ORDER BY a.series COLLATE NOCASE')
        values=[dict(id=r['id'],publisher=r['publisher'],series=r['series'],title=json.loads(r['value'])['title'],year=json.loads(r['value'])['start_year'],followed_on=r['followed_on'],next_at=r['next_at'],backfill=bool(r['backfill'])) for r in rows]
        values.extend(dict(id='gcd:'+str(r['id']),publisher=r['publisher'],series=r['series'],title=json.loads(r['value'])['title'],year=json.loads(r['value'])['start_year'],followed_on=r['followed_on'],next_at=r['next_at'],backfill=bool(r['backfill'])) for r in c.execute('SELECT * FROM gcd_added a WHERE NOT EXISTS(SELECT 1 FROM unfollowed u WHERE u.publisher=a.publisher AND u.series=a.series)'))
        return values
def tracked_entry(pub,series):
    with conn() as c:
        row=c.execute('SELECT * FROM added WHERE publisher=? AND series=?',(pub,series)).fetchone()
        if row:return dict(row)|{'value':json.loads(row['value'])}
        row=c.execute('SELECT * FROM gcd_added WHERE publisher=? AND series=?',(pub,series)).fetchone()
        return gcd_row(row) if row else None

def is_followed(pub,series):
    if not tracked_entry(pub,series):return False
    with conn() as c:return not bool(c.execute('SELECT 1 FROM unfollowed WHERE publisher=? AND series=?',(pub,series)).fetchone())
def set_followed(pub,series,enabled):
    item=tracked_entry(pub,series)
    if not item:return False
    with conn() as c:
        if enabled:
            if not c.execute('DELETE FROM unfollowed WHERE publisher=? AND series=?',(pub,series)).rowcount:return True
            next_at=int(time.time())+86400
            if item['value'].get('gcd_id'):
                c.execute('UPDATE gcd_added SET followed_on=?,backfill=0,next_at=? WHERE publisher=? AND series=?',(dt.date.today().isoformat(),next_at,pub,series))
            else:
                c.execute('UPDATE added SET followed_on=?,backfill=0 WHERE publisher=? AND series=?',(dt.date.today().isoformat(),pub,series))
                c.execute('INSERT OR REPLACE INTO auto_volume VALUES (?,?)',(item['id'],next_at))
        else:
            c.execute('INSERT OR IGNORE INTO unfollowed VALUES (?,?)',(pub,series))
            c.execute("DELETE FROM bulk_requests WHERE publisher=? AND series=? AND origin='automatic' AND status IN ('pending','checking')",(pub,series))
    return enabled

def source_check(pub,series,num):
    with conn() as c:
        r=c.execute('SELECT * FROM source_checks WHERE publisher=? AND series=? AND number=?',(pub,series,num)).fetchone()
    return dict(r) if r else None
def save_source_check(pub,series,num,result,filename):
    with conn() as c:
        c.execute('INSERT OR REPLACE INTO source_checks VALUES (?,?,?,?,?,?,?,?,?)',(pub,series,num,result['state'],time.time(),result.get('message'),result.get('page'),result.get('direct'),filename))
    return {k:v for k,v in source_check(pub,series,num).items() if k not in ('direct','filename')}
def source_checks(pub,series):
    with conn() as c:
        return [dict(r) for r in c.execute('SELECT number,state,checked_at,message,page FROM source_checks WHERE publisher=? AND series=?',(pub,series))]


def note_recent_addition(pub,series,at=None):
    with conn() as c:
        c.execute('INSERT INTO series_recent VALUES (?,?,?) ON CONFLICT(publisher,series) DO UPDATE SET added_at=max(series_recent.added_at,excluded.added_at)',(pub,series,float(at or time.time())))

def recent_additions():
    with conn() as c:return {(r['publisher'],r['series']):r['added_at'] for r in c.execute('SELECT * FROM series_recent')}
