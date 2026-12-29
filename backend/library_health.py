"""Read-only, persistent archive health scan. Runs independently at idle priority."""
import json, pathlib, sqlite3, time, re, os, sys, types, subprocess, logging, zipfile
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'
INDEX=DATA/'archive.sqlite3'
DB=DATA/'library-health.sqlite3'
SCHEMA="""
CREATE TABLE IF NOT EXISTS health(id TEXT PRIMARY KEY,rel TEXT NOT NULL,publisher TEXT NOT NULL,series TEXT NOT NULL,title TEXT NOT NULL,year INTEGER,format TEXT NOT NULL,number TEXT,naming TEXT,duplicate INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'pending',message TEXT,checked_at REAL,size INTEGER,mtime INTEGER);
CREATE INDEX IF NOT EXISTS health_status ON health(status,id);
CREATE INDEX IF NOT EXISTS health_pub_series ON health(publisher,series,number);
CREATE INDEX IF NOT EXISTS health_duplicate ON health(duplicate,publisher,series,number);
CREATE INDEX IF NOT EXISTS health_naming ON health(naming,publisher,series);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
"""
def conn():
    c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL');c.executescript(SCHEMA);return c
def meta(c,key,default=None):
    r=c.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
    return r[0] if r else default
def setmeta(c,key,value):
    c.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(key,str(value)))
def classify(cv,row):
    ident=cv.identity(row,{})
    num=ident[3] if ident else None
    title=row['title']
    if num:return num,None
    # Collected editions, annuals and extras are legitimate; never call them corrupt.
    if re.search(r'(?i)\b(?:annual|special|omnibus|tpb|trade paperback|compendium|collection|complete|graphic novel|preview|ashcan|cover|gallery|one[- ]shot|extras|digest|reprint|fcbd|free comic book day|volume|vol\.?|issues?\s*\d+\s*[-–]\s*\d+)\b',title):return None,None
    if row['publisher'].casefold() in {'extras','doubles','#dubs','unknown','unorganized','#unorganized'}:return None,None
    return None,'Issue number not recognized'
def sync(cv):
    if not INDEX.is_file():return
    with sqlite3.connect('file:'+str(INDEX)+'?mode=ro',uri=True,timeout=10) as idx:
        idx.row_factory=sqlite3.Row
        inventory=[dict(r) for r in idx.execute('SELECT id,rel,publisher,series,title,year,format FROM comics')]
    with conn() as c:
        c.execute('CREATE TEMP TABLE current_ids(id TEXT PRIMARY KEY)')
        c.executemany('INSERT INTO current_ids VALUES (?)',[(r['id'],) for r in inventory])
        c.execute('DELETE FROM health WHERE id NOT IN (SELECT id FROM current_ids)')
        known={r[0] for r in c.execute('SELECT id FROM health')}
        new=[]
        for r in inventory:
            if r['id'] in known:continue
            n,naming=classify(cv,r)
            new.append(tuple(r[k] for k in ('id','rel','publisher','series','title','year','format'))+(n,naming))
        c.executemany('INSERT OR IGNORE INTO health(id,rel,publisher,series,title,year,format,number,naming) VALUES (?,?,?,?,?,?,?,?,?)',new)
        c.execute("UPDATE health SET duplicate=0 WHERE duplicate<>0")
        c.execute("""WITH groups AS (SELECT publisher,series,number,count(*) AS n FROM health WHERE number IS NOT NULL GROUP BY publisher,series,number HAVING n>1) UPDATE health SET duplicate=(SELECT n FROM groups g WHERE g.publisher=health.publisher AND g.series=health.series AND g.number=health.number) WHERE (publisher,series,number) IN (SELECT publisher,series,number FROM groups)""")
        setmeta(c,'synced',time.time())
        if not meta(c,'started'):setmeta(c,'started',time.time())
        c.commit()
    return len(new)
def overview(kind='errors',publisher='',q='',page=1,limit=50):
    with conn() as c:
        summary=dict(c.execute("""SELECT count(*) total,sum(status<>'pending') checked,sum(status='ok') passed,sum(status='error') errors,sum(status='review') review,sum(status='pending') pending,sum(duplicate>1) duplicate_files,sum(naming IS NOT NULL) naming FROM health""").fetchone())
        summary={k:int(v or 0) for k,v in summary.items()}
        summary['duplicate_groups']=c.execute('SELECT count(*) FROM (SELECT 1 FROM health WHERE duplicate>1 GROUP BY publisher,series,number)').fetchone()[0]
        summary['last_checked']=float(c.execute('SELECT coalesce(max(checked_at),0) FROM health').fetchone()[0])
        summary['synced']=float(meta(c,'synced',0))
        summary['started']=float(meta(c,'started',0))
        summary['running']=bool(summary['pending'] or not summary['synced'])
        summary['publishers']=[r[0] for r in c.execute('SELECT DISTINCT publisher FROM health ORDER BY publisher COLLATE NOCASE')]
        filter_sql={'errors':"status='error'",'review':"status='review'",'duplicates':'duplicate>1','naming':'naming IS NOT NULL','passed':"status='ok'",'all':'1=1'}.get(kind,"status='error'")
        conditions=[filter_sql];args=[]
        if publisher:conditions.append('publisher=?');args.append(publisher)
        if q:conditions.append('(lower(title) LIKE ? OR lower(series) LIKE ?)');args.extend(['%'+q.casefold()+'%']*2)
        where=' WHERE '+' AND '.join(conditions)
        n=c.execute('SELECT count(*) FROM health'+where,args).fetchone()[0]
        page=max(1,min(max(1,(n+limit-1)//limit),page))
        rows=[dict(r) for r in c.execute('SELECT id,rel,publisher,series,title,year,format,number,naming,duplicate,status,message,checked_at FROM health'+where+' ORDER BY publisher COLLATE NOCASE,series COLLATE NOCASE,CAST(number AS REAL),title COLLATE NOCASE LIMIT ? OFFSET ?',args+[limit,(page-1)*limit])]
        return {'summary':summary,'items':rows,'total':n,'page':page,'pages':max(1,(n+limit-1)//limit)}
def rescan():
    with conn() as c:
        if c.execute("SELECT count(*) FROM health WHERE status='pending'").fetchone()[0]:raise ValueError('Health scan already running')
        c.execute("UPDATE health SET status='pending',message=NULL,checked_at=NULL")
        setmeta(c,'started',time.time())
    return {'started':True}
def rar_integrity(p):
    # p7zip on this server cannot decompress many RAR variants. Use the
    # same libarchive codec as the working reader and stream every member.
    import ctypes as C, ctypes.util
    lib=C.CDLL(ctypes.util.find_library('archive'))
    P=C.c_void_p;CP=C.c_char_p;SZ=C.c_size_t
    def f(name,typ,args):
        fn=getattr(lib,name);fn.restype=typ;fn.argtypes=args;return fn
    new=f('archive_read_new',P,[]);formats=f('archive_read_support_format_all',C.c_int,[P]);filters=f('archive_read_support_filter_all',C.c_int,[P]);op=f('archive_read_open_filename',C.c_int,[P,CP,SZ]);next_header=f('archive_read_next_header',C.c_int,[P,C.POINTER(P)]);size=f('archive_entry_size',C.c_longlong,[P]);read=f('archive_read_data',C.c_ssize_t,[P,P,SZ]);free=f('archive_read_free',C.c_int,[P]);err=f('archive_error_string',CP,[P])
    handle=new()
    def fail():
        text=(err(handle) or b'RAR read failed').decode(errors='replace').lower()
        if any(x in text for x in ('unsupported','password','encrypt','not supported')):raise NotImplementedError(text)
        raise ValueError('RAR archive integrity test failed')
    try:
        formats(handle);filters(handle)
        if op(handle,os.fsencode(p),65536)<0:fail()
        entry=P();buf=C.create_string_buffer(1024*1024)
        while True:
            code=next_header(handle,C.byref(entry))
            if code==1:break
            if code<-20:fail()
            expected=size(entry);total=0
            while True:
                count=read(handle,buf,len(buf))
                if count==0:break
                if count<0:fail()
                total+=count
            if expected>=0 and total!=expected:raise ValueError('Incomplete RAR member')
    finally:free(handle)

def check(s,row):
    p=s.ROOT/row['rel']
    try:
        if p.resolve()!=p or s.ROOT not in p.parents:return 'review','Path is not a regular archive',None,None
        stat=p.stat()
        if not p.is_file():return 'error','Archive is missing',None,None
        if not stat.st_size:return 'error','Empty file',stat.st_size,stat.st_mtime_ns
    except FileNotFoundError:return 'error','Archive is missing',None,None
    except OSError:return 'review','Could not access archive',None,None
    try:
        with p.open('rb') as f:header=f.read(512)
        if not (header.startswith((b'PK',b'Rar!\x1a\x07',b'7z\xbc\xaf\x27\x1c',b'%PDF')) or header[257:262]==b'ustar' or p.suffix.lower()=='.cbt'):
            return 'error','Unrecognized archive signature',stat.st_size,stat.st_mtime_ns
        kind,pages=s.get_manifest(p)
        # A full archive container test checks all compressed members and their CRCs.
        # PDF has no archive CRC; validate its page count and first page.
        if header.startswith(b'Rar!'):
            rar_integrity(p)
        elif kind!='pdf':
            result=subprocess.run(['7z','t','-bb0','-bsp0','-bso0','-bse2','--',str(p)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=180)
            if result.returncode:
                msg=result.stderr.decode('utf8','replace').lower()
                if any(x in msg for x in ('password','encrypted','unsupported','cannot open file','permission denied')):
                    return 'review','Archive test unavailable or encrypted',stat.st_size,stat.st_mtime_ns
                return 'error','Archive integrity test failed',stat.st_size,stat.st_mtime_ns
        s.render(p,0,True)
        actual=p.stat()
        if (actual.st_size,actual.st_mtime_ns)!=(stat.st_size,stat.st_mtime_ns):return 'pending','File changed during scan',None,None
        return 'ok',('PDF page count and first page checked' if kind=='pdf' else 'Archive integrity and first page checked'),stat.st_size,stat.st_mtime_ns
    except (TimeoutError,subprocess.TimeoutExpired):return 'review','Check timed out; not confirmed damaged',stat.st_size,stat.st_mtime_ns
    except NotImplementedError:return 'review','Archive codec unsupported; not confirmed damaged',stat.st_size,stat.st_mtime_ns
    except PermissionError:return 'review','Permission denied',stat.st_size,stat.st_mtime_ns
    except (ValueError,zipfile.BadZipFile,s.UnidentifiedImageError,subprocess.CalledProcessError,KeyError) as e:return 'error','Reader could not open archive or first page',stat.st_size,stat.st_mtime_ns
    except OSError:return 'review','Read unavailable; not confirmed damaged',stat.st_size,stat.st_mtime_ns
    except Exception:return 'review','Unable to verify archive',stat.st_size,stat.st_mtime_ns
def worker():
    # The download module mutates active job history at import; this scanner never imports it.
    sys.modules['downloads']=types.SimpleNamespace()
    import server as s
    last=0
    while True:
        try:
            if time.time()-last>600:
                sync(s.comicvine);last=time.time()
            with conn() as c:
                rows=[dict(r) for r in c.execute("SELECT * FROM health WHERE status='pending' ORDER BY id LIMIT 32")]
            if not rows:time.sleep(20);continue
            for row in rows:
                status,message,size,mtime=check(s,row)
                with conn() as c:c.execute('UPDATE health SET status=?,message=?,checked_at=?,size=?,mtime=? WHERE id=?',(status,message,time.time(),size,mtime,row['id']))
        except Exception:
            logging.exception('Health scan deferred');time.sleep(15)
if __name__=='__main__':worker()
