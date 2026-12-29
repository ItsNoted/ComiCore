"""Persistent, opt-in metadata-only notifications from successful scheduled feed scans."""
import hashlib, pathlib, sqlite3, time

DB=pathlib.Path(__file__).resolve().parent/'data'/'release-notifications.sqlite3'
KINDS=('issue','bundle')

def connect():
    c=sqlite3.connect(DB,timeout=5)
    c.row_factory=sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS prefs(kind TEXT PRIMARY KEY, enabled_since INTEGER NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, listed INTEGER NOT NULL, detected INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0)")
    c.execute("CREATE INDEX IF NOT EXISTS alerts_recent ON alerts(detected DESC)")
    return c

def state():
    with connect() as c:
        enabled={r['kind']:bool(r['enabled_since']) for r in c.execute('SELECT * FROM prefs')}
        rows=[dict(r) for r in c.execute('SELECT * FROM alerts ORDER BY detected DESC,listed DESC,id LIMIT 100')]
        unread=c.execute('SELECT count(*) FROM alerts WHERE seen=0').fetchone()[0]
    return {'issue':enabled.get('issue',False),'bundle':enabled.get('bundle',False),'unread':unread,'items':rows}

def set_preference(kind,enabled,now=None):
    if kind not in KINDS or type(enabled) is not bool:raise ValueError('Invalid notification preference')
    now=int(time.time()) if now is None else now
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        prev=c.execute('SELECT enabled_since FROM prefs WHERE kind=?',(kind,)).fetchone()
        if bool(prev and prev[0]) != enabled:
            c.execute('INSERT OR REPLACE INTO prefs VALUES (?,?)',(kind,now if enabled else 0))
    return state()

def mark_read():
    with connect() as c:c.execute('UPDATE alerts SET seen=1 WHERE seen=0')
    return state()

def observe(previous,result,now=None):
    # Not called by search, reserve backfill, or metadata repair. A fresh
    # installation establishes a baseline; older listings never become alerts.
    if not previous.get('updated') or not previous.get('channels'):return
    now=int(time.time()) if now is None else now
    old={str(i.get('page','')).rstrip('/') for i in previous.get('items',[])+previous.get('extras',[])}
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        enabled={r['kind']:r['enabled_since'] for r in c.execute('SELECT * FROM prefs') if r['enabled_since']}
        for i in result.get('items',[])+result.get('extras',[]):
            kind=i.get('kind','issue')
            page=str(i.get('page','')).rstrip('/')
            listed=int(i.get('listed') or 0)
            if kind not in enabled or not page or page in old or listed<=max(enabled[kind],previous['updated']) or listed>now+3600:continue
            name=str(i.get('title',''))[:300]
            if kind=='issue':name+=' #'+str(i.get('number',''))[:16]+' ('+str(i.get('year',''))[:4]+')'
            if not name.strip():continue
            ident=hashlib.sha256(page.encode()).hexdigest()
            c.execute('INSERT OR IGNORE INTO alerts(id,kind,title,listed,detected) VALUES (?,?,?,?,?)',(ident,kind,name,listed,now))
        # Keep the newest hundred visible; retain dedup identities for the
        # lifetime of the feed's 30-day horizon.
        c.execute('DELETE FROM alerts WHERE detected<?',(now-90*86400,))
