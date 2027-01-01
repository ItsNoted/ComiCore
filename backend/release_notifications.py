"""Persistent, opt-in metadata-only notifications from successful scheduled feed scans."""
import hashlib, pathlib, sqlite3, time, re, urllib.parse

DB=pathlib.Path(__file__).resolve().parent/'data'/'release-notifications.sqlite3'
KINDS=('issue','bundle','automatic_download')

def connect():
    c=sqlite3.connect(DB,timeout=5)
    c.row_factory=sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS prefs(kind TEXT PRIMARY KEY, enabled_since INTEGER NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, listed INTEGER NOT NULL, detected INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0)")
    c.execute("CREATE INDEX IF NOT EXISTS alerts_recent ON alerts(detected DESC)")
    c.execute("CREATE TABLE IF NOT EXISTS cleared_alerts(id TEXT PRIMARY KEY, cleared INTEGER NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS pending_bundles(id TEXT PRIMARY KEY, page TEXT NOT NULL, title TEXT NOT NULL, listed INTEGER NOT NULL, detected INTEGER NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS ntfy_connection(id INTEGER PRIMARY KEY CHECK(id=1), server TEXT NOT NULL, topic TEXT NOT NULL)")
    return c

def state():
    with connect() as c:
        enabled={r['kind']:bool(r['enabled_since']) for r in c.execute('SELECT * FROM prefs')}
        rows=[dict(r) for r in c.execute('SELECT * FROM alerts WHERE NOT EXISTS (SELECT 1 FROM cleared_alerts d WHERE d.id=alerts.id) ORDER BY detected DESC,listed DESC,id LIMIT 100')]
        unread=c.execute('SELECT count(*) FROM alerts WHERE seen=0 AND NOT EXISTS (SELECT 1 FROM cleared_alerts d WHERE d.id=alerts.id)').fetchone()[0]
    return {'issue':enabled.get('issue',False),'bundle':enabled.get('bundle',False),'automatic_download':enabled.get('automatic_download',False),'unread':unread,'items':rows}

def set_preference(kind,enabled,now=None):
    if kind not in KINDS or type(enabled) is not bool:raise ValueError('Invalid notification preference')
    now=(time.time() if kind=='automatic_download' else int(time.time())) if now is None else now
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        prev=c.execute('SELECT enabled_since FROM prefs WHERE kind=?',(kind,)).fetchone()
        if bool(prev and prev[0]) != enabled:
            c.execute('INSERT OR REPLACE INTO prefs VALUES (?,?)',(kind,now if enabled else 0))
    return state()

def ntfy_settings():
    with connect() as c:
        r=c.execute("SELECT server,topic FROM ntfy_connection WHERE id=1").fetchone()
    return dict(server=r['server'] if r else '',topic=r['topic'] if r else '',configured=bool(r and r['server'] and r['topic']))

def set_ntfy_settings(server,topic,now=None):
    if not isinstance(server,str) or not isinstance(topic,str):raise ValueError('Enter a server URL and topic.')
    server=server.strip().rstrip('/');topic=topic.strip()
    if server or topic:
        if not server or len(server)>500 or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',topic):raise ValueError('Enter a valid server URL and topic (letters, numbers, dashes, underscores).')
        try:
            u=urllib.parse.urlsplit(server)
            if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment or not re.fullmatch(r'[A-Za-z0-9.:-]+',u.hostname) or not re.fullmatch(r'[A-Za-z0-9._~/-]*',u.path) or any(x in ('.','..') for x in u.path.split('/')) or (u.port is not None and not 1<=u.port<=65535):raise ValueError()
        except ValueError:raise ValueError('Use an HTTP or HTTPS ntfy server URL without credentials, query or fragment.')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        prior=c.execute("SELECT server,topic FROM ntfy_connection WHERE id=1").fetchone()
        if not prior or (prior['server'],prior['topic'])!=(server,topic):
            c.execute('INSERT OR REPLACE INTO ntfy_connection VALUES (1,?,?)',(server,topic))
            # Existing completions must never be sent to a newly configured destination.
            c.execute("UPDATE prefs SET enabled_since=? WHERE kind='automatic_download' AND enabled_since>0",(time.time() if now is None else now,))
    return ntfy_settings()

def automatic_download_destination(finished):
    # No destination or future-only preference means no external notification.
    with connect() as c:
        r=c.execute("SELECT p.enabled_since,n.server,n.topic FROM prefs p JOIN ntfy_connection n ON n.id=1 WHERE p.kind='automatic_download'").fetchone()
    if r and r['enabled_since'] and r['server'] and r['topic'] and finished is not None and finished>=r['enabled_since']:
        return dict(server=r['server'],topic=r['topic'])
    return None

def clear_inbox(now=None):
    now=int(time.time()) if now is None else now
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('INSERT OR IGNORE INTO cleared_alerts(id,cleared) SELECT id,? FROM alerts',(now,))
        c.execute('UPDATE alerts SET seen=1 WHERE seen=0')
    return state()

def mark_read():
    with connect() as c:c.execute('UPDATE alerts SET seen=1 WHERE seen=0')
    return state()

def observe(previous,result,now=None,eligible_bundles=(),confirmed_bundles=()):
    # Not called by search, reserve backfill, or metadata repair. A fresh
    # installation establishes a baseline; older listings never become alerts.
    if not previous.get('updated') or not previous.get('channels'):return
    now=int(time.time()) if now is None else now
    old={str(i.get('page','')).rstrip('/') for i in previous.get('items',[])+previous.get('extras',[])}
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        enabled={r['kind']:r['enabled_since'] for r in c.execute('SELECT * FROM prefs') if r['enabled_since']}
        eligible=set(eligible_bundles);confirmed=set(confirmed_bundles)
        for i in result.get('items',[])+result.get('extras',[]):
            kind=i.get('kind','issue')
            page=str(i.get('page','')).rstrip('/')
            listed=int(i.get('listed') or 0)
            if kind not in ('issue','bundle') or kind not in enabled or not page or page in old or listed<=max(enabled[kind],previous['updated']) or listed>now+3600:continue
            if kind=='bundle' and page not in eligible:continue
            if kind=='issue' and not re.fullmatch(r'\d+(?:\.\d+)?',str(i.get('number',''))):continue
            name=str(i.get('title',''))[:300]
            if kind=='issue':name+=' #'+str(i.get('number',''))[:16]+' ('+str(i.get('year',''))[:4]+')'
            if not name.strip():continue
            ident=hashlib.sha256(page.encode()).hexdigest()
            if kind=='bundle' and page not in confirmed:
                c.execute('INSERT OR IGNORE INTO pending_bundles VALUES (?,?,?,?,?)',(ident,page,name,listed,now))
            else:c.execute('INSERT OR IGNORE INTO alerts(id,kind,title,listed,detected) VALUES (?,?,?,?,?)',(ident,kind,name,listed,now))
        # Keep the newest hundred visible; retain dedup identities for the
        # lifetime of the feed's 30-day horizon.
        c.execute('DELETE FROM alerts WHERE detected<?',(now-90*86400,))


def confirm_bundle(page,now=None):
    now=int(time.time()) if now is None else now
    page=str(page).rstrip('/')
    with connect() as c:
        enabled=c.execute("SELECT enabled_since FROM prefs WHERE kind='bundle'").fetchone()
        row=c.execute('SELECT * FROM pending_bundles WHERE page=?',(page,)).fetchone()
        if row and enabled and enabled[0] and row['listed']>enabled[0]:
            c.execute('INSERT OR IGNORE INTO alerts(id,kind,title,listed,detected) VALUES (?,?,?,?,?)',(row['id'],'bundle',row['title'],row['listed'],now))
        c.execute('DELETE FROM pending_bundles WHERE page=? OR detected<?',(page,now-7*86400))

def visible_state(data,pages):
    # Notification identity is the precise source listing, not a title search.
    by_id={hashlib.sha256(str(p).rstrip('/').encode()).hexdigest():p for p in pages}
    rows=[dict(x,page=by_id[x['id']]) for x in data['items'] if x['id'] in by_id]
    return {**data,'items':rows,'unread':sum(not r['seen'] for r in rows)}
