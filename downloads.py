"""User-initiated HTTPS comic downloads. No scraping, credential use or automatic downloads."""
import pathlib, urllib.parse, socket, ipaddress, ssl, http.client, time, threading, queue, json, os, uuid, re, shutil, zipfile
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'; OUT=DATA/'downloads'; OUT.mkdir(mode=0o700,exist_ok=True)
HISTORY=DATA/'downloads.json'
LIMIT=2*1024**3
QUEUE_CAPACITY=50
LOCK=threading.RLock(); Q=queue.Queue()
JOBS={}
FILE_HANDLER=None
def persist():
    temp=HISTORY.with_suffix('.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:
        json.dump(JOBS,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(temp,HISTORY)
if HISTORY.exists():
    try:JOBS=json.loads(HISTORY.read_text())
    except (OSError,ValueError):raise RuntimeError('Download history unreadable')
    for j in JOBS.values():
        if j['status'] in ('queued','downloading','filing'):j.update(status='interrupted',error='Service restarted')
        if j['status'] not in ('queued','downloading'):j.pop('url',None)
    persist()
def public(j):
    return {k:v for k,v in j.items() if k!='url'}
def list_jobs():
    with LOCK:return [public(j) for j in sorted(JOBS.values(),key=lambda x:x['created'],reverse=True)]
def queue_usage():
    with LOCK:
        return {'used':sum(j['status'] in ('queued','downloading','filing') for j in JOBS.values()),'capacity':QUEUE_CAPACITY}
def parse(url):
    if not isinstance(url,str) or len(url)>4096 or any(ord(c)<32 for c in url):raise ValueError('Invalid direct URL')
    u=urllib.parse.urlsplit(url)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443) or u.fragment:
        raise ValueError('Use a public HTTPS direct file URL')
    host=u.hostname.encode('idna').decode()
    if not re.fullmatch(r'[a-zA-Z0-9.-]+',host) or '.' not in host:raise ValueError('Invalid host')
    return u,host
def connect(url):
    u,host=parse(url);port=443
    answers=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
    if not answers or any(not ipaddress.ip_address(x[4][0].split('%')[0]).is_global for x in answers):
        raise ValueError('Private or reserved download hosts are blocked')
    ip=answers[0][4][0]
    class Pinned(http.client.HTTPSConnection):
        def connect(self):
            sock=socket.create_connection((ip,port),timeout=20)
            self.sock=ssl.create_default_context().wrap_socket(sock,server_hostname=host)
    c=Pinned(host,timeout=20);path=urllib.parse.urlunsplit(('', '', u.path or '/',u.query,''))
    c.request('GET',path,headers={'User-Agent':'SillyComicViewer/1.0','Accept':'application/octet-stream,application/zip,application/pdf','Accept-Encoding':'identity'})
    return c,c.getresponse()
def enqueue(url,filename,auto_format=False,target=None,origin="manual"):
    parse(url)
    if not isinstance(filename,str) or len(filename.encode('utf8'))>220 or not re.fullmatch(r'[^/\\\x00-\x1f]+\.(?:cbz|cbr|cb7|cbt|pdf)',filename,re.I) or filename.startswith(('.', '-')) or filename.strip()!=filename:
        raise ValueError('Enter a comic filename ending in CBZ, CBR, CB7, CBT or PDF')
    if (OUT/filename).exists():raise ValueError('That filename already exists')
    with LOCK:
        if sum(j['status'] in ('queued','downloading','filing') for j in JOBS.values())>=QUEUE_CAPACITY:raise ValueError('Download queue is full')
        if any(j['filename']==filename and j['status'] in ('queued','downloading','filing') for j in JOBS.values()):raise ValueError('File already queued')
        if target and any(j.get('target') and all(j['target'].get(k)==target.get(k) for k in ('publisher','series','number')) and (j['status'] in ('queued','downloading','filing') or (j['status']=='complete' and not j.get('filed'))) for j in JOBS.values()):raise ValueError('Issue already queued or held for filing')
        ident=uuid.uuid4().hex;j=dict(id=ident,filename=filename,url=url,status='queued',received=0,total=None,created=time.time(),finished=None,error=None,auto_format=bool(auto_format),target=target,filed=False,origin=origin)
        JOBS[ident]=j;persist()
    Q.put(ident)
    return public(j)
def lookup_failure(filename,target,state,message,origin='manual'):
    with LOCK:
        # Keep a single current source-lookup outcome per target/state.
        for j in JOBS.values():
            if j.get('target')==target and j['status'] in ('unmatched','ambiguous','unavailable','temporary'):
                j.update(status=state,error=message,finished=time.time(),created=time.time(),origin=origin);persist();return public(j)
        ident=uuid.uuid4().hex;now=time.time()
        j=dict(id=ident,filename=filename,status=state,received=0,total=None,created=now,finished=now,error=message,target=target,filed=False,origin=origin)
        JOBS[ident]=j;persist()
        return public(j)
def cancel(ident):
    with LOCK:
        j=JOBS.get(ident)
        if not j:raise ValueError('Download not found')
        if j['status'] in ('queued','downloading'):
            j.update(status='cancelled',finished=time.time());j.pop('url',None);persist()
        return public(j)
def retry_filing(ident):
    with LOCK:
        j=JOBS.get(ident)
        if not j or j.get('status')!='complete' or j.get('filed') or not j.get('target'):raise ValueError('No held file for this issue')
        src=OUT/j['filename'];target=dict(j['target'])
        if not src.is_file() or src.is_symlink():raise ValueError('Staged file unavailable')
        j.update(status='filing',error=None);persist()
    try:
        if not FILE_HANDLER:raise ValueError('Automatic filing unavailable')
        filed=FILE_HANDLER(src,target)
        with LOCK:j.update(status='complete',finished=time.time(),filed=True,filename=pathlib.Path(filed).name,location=str(filed),error=None);persist()
    except Exception as e:
        with LOCK:j.update(status='complete',finished=time.time(),filed=False,error='Downloaded; filing held: '+(str(e)[:140] if isinstance(e,ValueError) else 'could not verify or index file'));persist()
    return public(j)

def check_file(p,filename):
    with p.open('rb') as f:magic=f.read(512)
    ext=pathlib.Path(filename).suffix.lower()
    if ext=='.cbz':
        if not zipfile.is_zipfile(p):raise ValueError('File is not a valid ZIP comic')
        with zipfile.ZipFile(p) as z:
            if not any(pathlib.Path(n).suffix.lower() in ('.jpg','.jpeg','.png','.webp','.gif','.avif','.bmp') for n in z.namelist()):raise ValueError('Archive contains no comic images')
    elif ext=='.cbr' and not magic.startswith(b'Rar!\x1a\x07'):raise ValueError('File is not a RAR comic')
    elif ext=='.cb7' and not magic.startswith(b'7z\xbc\xaf\x27\x1c'):raise ValueError('File is not a 7z comic')
    elif ext=='.cbt' and magic[257:262]!=b'ustar':raise ValueError('File is not a TAR comic')
    elif ext=='.pdf' and not magic.startswith(b'%PDF-'):raise ValueError('File is not a PDF')
def worker():
    while True:
        ident=Q.get();c=None;part=OUT/('.'+ident+'.part')
        try:
            with LOCK:
                j=JOBS[ident]
                if j['status']!='queued':continue
                j['status']='downloading';persist()
            with LOCK:
                if j['status']=='cancelled':raise InterruptedError()
                url=j['url']
            resp=None
            for _ in range(4):
                c,resp=connect(url)
                if resp.status in (301,302,303,307,308):
                    loc=resp.getheader('Location');c.close();c=None
                    if not loc:raise ValueError('Invalid download redirect')
                    url=urllib.parse.urljoin(url,loc);continue
                break
            else:raise ValueError('Too many redirects')
            if resp.status!=200:raise ValueError('Download source returned HTTP '+str(resp.status))
            typ=(resp.getheader('Content-Type') or '').lower()
            if 'text/html' in typ or 'application/json' in typ:raise ValueError('Link is a web page, not a direct comic file')
            length=resp.getheader('Content-Length');total=int(length) if length and length.isdigit() else None
            if total is not None and (total<=0 or total>LIMIT):raise ValueError('File exceeds download size limit')
            if shutil.disk_usage(OUT).free<(total or LIMIT)+1024**3:raise ValueError('Not enough staging space')
            with LOCK:j['total']=total;persist()
            received=0;last=0
            with part.open('xb') as f:
                while True:
                    with LOCK:
                        if j['status']=='cancelled':raise InterruptedError()
                    b=resp.read(256*1024)
                    if not b:break
                    received+=len(b)
                    if received>LIMIT:raise ValueError('File exceeds download size limit')
                    f.write(b)
                    with LOCK:
                        j['received']=received
                        if time.monotonic()-last>1:persist();last=time.monotonic()
                f.flush();os.fsync(f.fileno())
            if not received or total is not None and total!=received:raise ValueError('Incomplete download')
            if j.get('auto_format'):
                with part.open('rb') as f:magic=f.read(512)
                ext=('.cbr' if magic.startswith(b'Rar!\x1a\x07') else '.cb7' if magic.startswith(b'7z\xbc\xaf\x27\x1c') else '.pdf' if magic.startswith(b'%PDF-') else '.cbt' if magic[257:262]==b'ustar' else '.cbz')
                with LOCK:j['filename']=str(pathlib.Path(j['filename']).with_suffix(ext))
            check_file(part,j['filename'])
            with LOCK:
                if j['status']=='cancelled':raise InterruptedError()
                dest=OUT/j['filename'];os.link(part,dest);part.unlink()
                j.update(status='filing' if j.get('target') else 'complete',total=received,finished=None if j.get('target') else time.time(),error=None,location=str(dest));j.pop('url',None);persist()
            if j.get('target'):
                try:
                    if not FILE_HANDLER:raise ValueError('Automatic filing unavailable')
                    filed=FILE_HANDLER(dest,j['target'])
                    with LOCK:
                        j.update(status='complete',finished=time.time(),filed=True,filename=pathlib.Path(filed).name,location=str(filed),error=None)
                        if j.get('origin')=='automatic':j.update(ntfy_status='pending',ntfy_next=0)
                        persist()
                except Exception as e:
                    with LOCK:j.update(status='complete',finished=time.time(),filed=False,error='Downloaded; filing held: '+(str(e)[:140] if isinstance(e,ValueError) else 'could not verify or index file'),location=str(dest));persist()
        except InterruptedError:pass
        except (ValueError,OSError,http.client.HTTPException,ssl.SSLError,zipfile.BadZipFile) as e:
            with LOCK:
                if j['status']!='cancelled':j.update(status='failed',finished=time.time(),error=str(e)[:180] if isinstance(e,ValueError) else 'Download failed; check the direct link')
                persist()
        except Exception:
            with LOCK:
                if j['status']!='cancelled':j.update(status='failed',finished=time.time(),error='Download failed')
                persist()
        finally:
            if c:c.close()
            part.unlink(missing_ok=True)
            with LOCK:
                if j['status'] not in ('queued','downloading'):j.pop('url',None);persist()
            Q.task_done()
def automatic_notification_due(j,now):
    return j.get('origin')=='automatic' and j.get('status')=='complete' and j.get('filed') is True and j.get('ntfy_status')=='pending' and j.get('ntfy_next',0)<=now

def send_automatic_notification(j):
    target=j.get('target') or {}
    text=f"{target.get('series') or j.get('filename')} #{target.get('number') or '?'}"
    # The owner-designated ntfy topic; never include local paths, credentials or download URLs.
    body=(text+" filed successfully.").encode('utf-8')
    c=http.client.HTTPSConnection('push.urls.lol',timeout=8)
    try:
        c.request('POST','/Alerts',body=body,headers={'Title':'Comicore: automatic download','Content-Type':'text/plain; charset=utf-8','Tags':'books','Priority':'default'})
        r=c.getresponse();r.read(2048)
        if not 200<=r.status<300:raise OSError('ntfy HTTP '+str(r.status))
    finally:c.close()

def notification_worker():
    while True:
        try:
            with LOCK:
                pending=[dict(j) for j in JOBS.values() if automatic_notification_due(j,time.time())]
            for j in pending:
                try:
                    send_automatic_notification(j)
                    with LOCK:
                        JOBS[j['id']].update(ntfy_status='sent',ntfy_sent=time.time())
                        persist()
                except (OSError,http.client.HTTPException):
                    with LOCK:
                        JOBS[j['id']].update(ntfy_next=time.time()+300)
                        persist()
        except Exception:
            # A notification problem must never stop the download worker.
            pass
        time.sleep(3)

threading.Thread(target=worker,daemon=True).start()
threading.Thread(target=notification_worker,daemon=True,name='ntfy-auto-download').start()

