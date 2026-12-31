"""Optional local-only onboarding and password authentication for the test instance."""
import os,json,pathlib,secrets,hashlib,hmac,time,threading,tempfile,re
from http.cookies import SimpleCookie
import comicvine
DATA=pathlib.Path(__file__).resolve().parent/'data'
FILE=DATA/'setup.json'
LOCK=threading.RLock()
SESSIONS={}
FAILURES=[]
TTL=7*86400
ENABLED=os.environ.get('COMICS_ONBOARDING',os.environ.get('COMICS_MANUAL_ONLY',os.environ.get('COMICS_TEST_MANUAL_ONLY','0')))=='1'
def read():
    try:return json.loads(FILE.read_text())
    except FileNotFoundError:return {}
def save(value):
    fd,name=tempfile.mkstemp(dir=DATA,prefix='.setup-')
    try:
        with os.fdopen(fd,'w') as f:json.dump(value,f);f.flush();os.fsync(f.fileno())
        os.replace(name,FILE)
    finally:
        if os.path.exists(name):os.unlink(name)
def password_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),600000).hex()
def token(handler):
    try:
        c=SimpleCookie();c.load(handler.headers.get('Cookie',''));return c['comicore_session'].value if 'comicore_session' in c else ''
    except Exception:return ''
def authenticated(handler):
    if not ENABLED:return True
    with LOCK:
        if not read().get('password_hash'):return True
        return SESSIONS.get(hashlib.sha256(token(handler).encode()).hexdigest(),0)>time.time()
def create_session(handler):
    tok=secrets.token_urlsafe(32)
    with LOCK:
        now=time.time()
        for x in list(SESSIONS):
            if SESSIONS[x]<=now:SESSIONS.pop(x,None)
        SESSIONS[hashlib.sha256(tok.encode()).hexdigest()]=now+TTL
    handler.setup_cookie='comicore_session='+tok+'; Path=/; HttpOnly; SameSite=Strict; Max-Age='+str(TTL)
def status(handler):
    d=read() if ENABLED else {};a=authenticated(handler)
    return {'enabled':ENABLED,'complete':bool(d.get('complete')) if ENABLED else True,'password_configured':bool(d.get('password_hash')) if ENABLED else False,'authenticated':a,'cv_configured':bool(comicvine.KEY.is_file()) if a else False,'cv_connection':comicvine.connection_status() if a else 'not-configured','cv_discovery_configured':bool(comicvine.BACKUP_KEY.is_file()) if a else False,'cv_discovery_connection':comicvine.connection_status('discovery') if a else 'not-configured'}
def action(handler,path,d):
    if path=='/api/setup/login':
        with LOCK:
            now=time.time();FAILURES[:]=[t for t in FAILURES if now-t<300]
            if len(FAILURES)>=8:return handler.j({'error':'Too many attempts. Try again in five minutes.'},429)
            p=read();pw=d.get('password','')
            if not isinstance(pw,str) or len(pw)>128 or d.get('username')!='admin' or not p.get('password_hash') or not hmac.compare_digest(password_hash(pw,p['salt']),p['password_hash']):
                FAILURES.append(now);return handler.j({'error':'Incorrect username or password.'},401)
            FAILURES.clear();create_session(handler)
        return handler.j(status(handler)|{'authenticated':True})
    if not authenticated(handler):return handler.j({'error':'Sign in required.'},401)
    if path=='/api/setup/logout':
        with LOCK:SESSIONS.pop(hashlib.sha256(token(handler).encode()).hexdigest(),None)
        handler.setup_cookie='comicore_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
        return handler.j({'ok':True})
    if path=='/api/setup/password':
        pw=d.get('password','')
        if not isinstance(pw,str) or not 8<=len(pw)<=128:return handler.j({'error':'Use a password with 8–128 characters.'},422)
        with LOCK:
            p=read()
            if p.get('password_hash'):
                old=d.get('current','')
                if not isinstance(old,str) or len(old)>128 or not hmac.compare_digest(password_hash(old,p['salt']),p['password_hash']):return handler.j({'error':'Current password is incorrect.'},422)
            salt=secrets.token_hex(16);p.update(salt=salt,password_hash=password_hash(pw,salt));save(p);SESSIONS.clear();create_session(handler)
        return handler.j(status(handler)|{'authenticated':True})
    if path=='/api/setup/key':
        # The HTTP handler already enforces the configured private network, same origin and JSON.
        # Password-protected installations additionally require their authenticated session.
        key=d.get('key','');scope=d.get('scope','primary')
        if scope not in ('primary','discovery'):return handler.j({'error':'Invalid API key role.'},422)
        path_key=comicvine.BACKUP_KEY if scope=='discovery' else comicvine.KEY
        if not isinstance(key,str) or not re.fullmatch('[A-Za-z0-9]{24,100}',key.strip()):return handler.j({'error':'Enter a valid Comic Vine API key.'},422)
        with LOCK:
            fd,name=tempfile.mkstemp(dir=DATA,prefix='.cv-key-')
            with os.fdopen(fd,'w') as f:f.write(key.strip());f.flush();os.fsync(f.fileno())
            os.replace(name,path_key)
            # A replaced credential must not inherit the old key's auth failure.
            # Preserve the shared provider cooldown and rolling request budget.
            with comicvine.connection() as c:
                c.execute("DELETE FROM cached WHERE kind='provider' AND key IN (?,?)",('auth-'+scope,'connected-'+scope))
            comicvine.LAST_SUCCESS_RECORD.pop(scope,None)
        try:
            # Test the exact saved key even when background Discover is disabled.
            # This is one normal paced request under the aggregate allowance.
            previous=getattr(comicvine.REQUEST_CONTEXT,'key_test_scope',None)
            comicvine.REQUEST_CONTEXT.key_test_scope=scope
            try:comicvine.request('volumes',{'limit':1,'field_list':'id'})
            finally:comicvine.REQUEST_CONTEXT.key_test_scope=previous
            return handler.j({'configured':True,'connected':True})
        except comicvine.Temporary:
            return handler.j({'configured':True,'connected':False,'message':'Key saved. Comic Vine did not confirm the connection. You can retry later.'})
    if path=='/api/setup/finish':
        with LOCK:
            p=read();p['complete']=True;save(p)
        return handler.j(status(handler))
    return handler.j({'error':'Not found'},404)
