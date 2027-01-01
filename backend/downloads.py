"""User-initiated HTTPS comic downloads. No scraping, credential use or automatic downloads."""
import pathlib, urllib.parse, socket, ipaddress, ssl, http.client, time, threading, queue, json, os, uuid, re, shutil, zipfile
import release_notifications
import getcomics
from urllib.error import HTTPError
BASE=pathlib.Path(__file__).resolve().parent
DATA=BASE/'data'; OUT=DATA/'downloads'; OUT.mkdir(mode=0o700,parents=True,exist_ok=True)
HISTORY=DATA/'downloads.json'
QUEUE_STATE=DATA/'download-queue-state.json'
BUNDLE_BLOCKLIST=DATA/'bundle-blocklist.json'
LIMIT=2*1024**3
QUEUE_CAPACITY=50
TRANSFER_DELAY_SECONDS=2.0
ACTIVE=("queued","downloading","filing","paused","pausing")
class PauseTransfer(Exception):pass
LOCK=threading.RLock(); Q=queue.Queue(); QUEUE_GATE=threading.Condition(LOCK)
QUEUE_PAUSED=False
if QUEUE_STATE.exists():
    try:QUEUE_PAUSED=json.loads(QUEUE_STATE.read_text()).get('paused') is True
    except (OSError,ValueError,AttributeError):QUEUE_PAUSED=True
def queue_paused():
    with LOCK:return QUEUE_PAUSED
def set_queue_paused(paused):
    if type(paused) is not bool:raise ValueError('Choose Pause or Resume.')
    global QUEUE_PAUSED
    with QUEUE_GATE:
        temp=QUEUE_STATE.with_suffix('.tmp')
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as f:
            json.dump({'paused':paused},f);f.flush();os.fsync(f.fileno())
        os.replace(temp,QUEUE_STATE);QUEUE_PAUSED=paused;QUEUE_GATE.notify_all()
        return {'paused':QUEUE_PAUSED}
JOBS={}
BLOCKED={}
FILE_HANDLER=None
INBOX_COMPLETE_HANDLER=None
def persist():
    temp=HISTORY.with_suffix('.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:
        json.dump(JOBS,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(temp,HISTORY)
def bundle_key(page):
    try:
        p=urllib.parse.urlsplit(page or '')
        if p.scheme=='https' and p.netloc=='getcomics.org' and not p.query and not p.fragment and re.fullmatch(r'/(?:marvel|dc|other-comics)/[a-z0-9%-]+/?',p.path):
            return 'https://getcomics.org'+p.path.rstrip('/')
    except (TypeError,ValueError):pass
    return None

def blocked_bundle_pages():
    with LOCK:return sorted(BLOCKED)

def bundle_is_blocked(page):
    with LOCK:return bundle_key(page) in BLOCKED

def processed_bundle_pages():
    """Exact successfully processed archive sources, independent of issue coverage.
    A source that omits an advertised issue or includes a verified predecessor
    must not be downloaded repeatedly. Keep library issue counts truthful.
    Clear-history is presentation only; failed/unfiled jobs never qualify.
    """
    with LOCK:
        result=set()
        for j in JOBS.values():
            t=j.get('target') or {}
            if t.get('kind')!='bundle' or j.get('status')!='complete' or not j.get('filed'):continue
            counts=(j.get('bundle_result') or {}).get('counts') or {}
            if counts.get('unmatched') or counts.get('invalid') or not (counts.get('imported',0) or counts.get('duplicate',0)):continue
            page=bundle_key(t.get('release_page'))
            if page:result.add(page)
        return sorted(result)

def bundle_is_processed(page):
    return bundle_key(page) in processed_bundle_pages()

def persist_bundle_blocks():
    temp=BUNDLE_BLOCKLIST.with_suffix('.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:
        json.dump(BLOCKED,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(temp,BUNDLE_BLOCKLIST)

def refresh_bundle_blocks():
    # Definitive link errors are distinct from a transfer interruption,
    # rate limit, disk space, cancellation or an archive held for filing.
    # Repeated 401/403 indicates an inaccessible listing, not a reason
    # to keep hitting the upstream service. Exact listing only; no
    # publisher/series-wide blocks, signed URLs or credentials saved.
    with LOCK:
        attempts={};changed=False
        for j in sorted(JOBS.values(),key=lambda x:x.get('created',0)):
            t=j.get('target') or {}
            page=bundle_key(t.get('release_page')) if t.get('kind')=='bundle' else None
            if not page or page in BLOCKED:continue
            if j.get('status')=='complete':
                attempts.pop(page,None);continue
            if j.get('status')!='failed':continue
            error=str(j.get('error') or '')
            status=re.fullmatch(r'Download source returned HTTP (401|403|404|410)',error)
            definitive=bool(status and status[1] in ('404','410')) or error=='Link is a web page, not a direct comic file'
            repeated=bool(status and status[1] in ('401','403'))
            if not definitive and not repeated:continue
            attempts[page]=attempts.get(page,0)+1
            if definitive or attempts[page]>=2:
                BLOCKED[page]={'reason':error,'attempts':attempts[page],'blocked_at':j.get('finished') or j.get('created') or time.time()}
                changed=True
        if changed:persist_bundle_blocks()
    return blocked_bundle_pages()

if BUNDLE_BLOCKLIST.exists():
    try:
        loaded=json.loads(BUNDLE_BLOCKLIST.read_text())
        if not isinstance(loaded,dict) or any(bundle_key(k)!=k or not isinstance(v,dict) for k,v in loaded.items()):raise ValueError('Invalid bundle blocklist')
        BLOCKED=loaded
    except (OSError,ValueError):raise RuntimeError('Bundle blocklist unreadable')
if HISTORY.exists():
    try:JOBS=json.loads(HISTORY.read_text())
    except (OSError,ValueError):raise RuntimeError('Download history unreadable')
    for j in JOBS.values():
        if j['status']=='queued' and j.get('url'):
            continue  # durable waiting jobs survive restart, including provider cooldown
        if j['status'] in ('queued','downloading','filing'):
            staged=OUT/pathlib.Path(j.get('filename','')).name
            if j['status']=='filing' and (j.get('target') or {}).get('kind')=='bundle' and staged.is_file() and not staged.is_symlink():
                j.update(status='complete',filed=False,error='Downloaded; filing interrupted by restart',bundle_retry_at=0)
                j.pop('bundle_retry_signature',None)
            else:j.update(status='interrupted',error='Service restarted')
        if j['status']=='pausing':j['status']='paused'
        if j['status'] not in ('queued','downloading','paused'):j.pop('url',None)
    persist()
    refresh_bundle_blocks()
def staged_path(j):
    """Return only the exact existing, unfiled archive owned by this job."""
    if j.get('status')!='complete' or j.get('filed') or not (j.get('target') or j.get('error')):return None
    name=j.get('filename')
    if not isinstance(name,str) or pathlib.Path(name).name!=name or name.startswith('.') or '/' in name or chr(92) in name:return None
    p=OUT/name
    if j.get('location')!=str(p) or p.is_symlink() or not p.is_file() or p.resolve().parent!=OUT.resolve():return None
    if not isinstance(j.get('received'),int) or j['received']<=0 or p.stat().st_size!=j['received']:return None
    if any(x is not j and (x.get('location')==str(p) or x.get('filename')==name and x.get('status') in ACTIVE) for x in JOBS.values()):return None
    return p

def manage_staged(ident,action,confirmed=False):
    if action not in ('delete','move') or confirmed is not True:raise ValueError('Confirm the staged-file action first.')
    with LOCK:
        j=JOBS.get(ident)
        if not j:raise ValueError('Unknown transfer.')
        src=staged_path(j)
        if not src:raise ValueError('This is not an available unfiled staged archive.')
        st=src.stat()
        dest=None
        if action=='move':
            folder=DATA/'review-downloads'
            folder.mkdir(mode=0o700,exist_ok=True)
            if folder.is_symlink() or folder.resolve().parent!=DATA.resolve():raise ValueError('Review folder unavailable.')
            dest=folder/src.name
            if dest.exists() or dest.is_symlink():dest=folder/(src.stem+'-'+ident[:8]+src.suffix)
            os.link(src,dest)
            if dest.stat().st_ino!=st.st_ino or dest.stat().st_size!=st.st_size:
                dest.unlink();raise ValueError('Could not verify the moved file.')
        if src.is_symlink() or src.stat().st_ino!=st.st_ino or src.stat().st_size!=st.st_size:
            if dest:dest.unlink()
            raise ValueError('Staged file changed; retry.')
        try:src.unlink()
        except OSError:
            if dest:dest.unlink()
            raise
        j.update(status='discarded' if action=='delete' else 'moved',filed=False,location=str(dest) if dest else None,staged_action=action,staged_action_at=time.time(),error='Staged archive deleted by user' if action=='delete' else 'Moved to review folder')
        persist()
        return public(j)

def public(j):
    result={k:v for k,v in j.items() if k not in ('url','resume_validator','clear_hidden')}
    result['staged_file']=bool(staged_path(j))
    t=j.get('target') or {}
    if t.get('kind')=='bundle' and bundle_is_blocked(t.get('release_page')):result['blocklisted']=True
    return result
def list_jobs():
    with LOCK:return [public(j) for j in sorted(JOBS.values(),key=lambda x:x['created'],reverse=True) if not j.get('clear_hidden')]
def queue_usage():
    with LOCK:
        return {'used':sum(j['status'] in ACTIVE for j in JOBS.values()),'capacity':QUEUE_CAPACITY,'paused':QUEUE_PAUSED}
def parse(url):
    if not isinstance(url,str) or len(url)>4096 or any(ord(c)<32 for c in url):raise ValueError('Invalid direct URL')
    u=urllib.parse.urlsplit(url)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443) or u.fragment:
        raise ValueError('Use a public HTTPS direct file URL')
    host=u.hostname.encode('idna').decode()
    if not re.fullmatch(r'[a-zA-Z0-9.-]+',host) or '.' not in host:raise ValueError('Invalid host')
    return u,host
def connect(url,offset=0,validator=None):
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
    headers={'User-Agent':'SillyComicViewer/1.0','Accept':'application/octet-stream,application/zip,application/pdf','Accept-Encoding':'identity'}
    if offset and validator:headers.update(Range=f'bytes={offset}-',**{'If-Range':validator})
    c.request('GET',path,headers=headers)
    return c,c.getresponse()
def enqueue(url,filename,auto_format=False,target=None,origin="manual"):
    parse(url)
    allowed=r'[^/\\\x00-\x1f]+\.(?:zip)' if target and target.get('kind')=='bundle' else r'[^/\\\x00-\x1f]+\.(?:cbz|cbr|cb7|cbt|pdf)'
    if not isinstance(filename,str) or len(filename.encode('utf8'))>220 or not re.fullmatch(allowed,filename,re.I) or filename.startswith(('.', '-')) or filename.strip()!=filename:
        raise ValueError('Enter a comic filename ending in CBZ, CBR, CB7, CBT or PDF')
    if (OUT/filename).exists():raise ValueError('That filename already exists')
    with LOCK:
        if target and target.get('kind')=='bundle' and bundle_is_blocked(target.get('release_page')):raise ValueError('Bundle source is blocklisted after a confirmed link failure.')
        if target and target.get('kind')=='bundle' and bundle_is_processed(target.get('release_page')):raise ValueError('This exact bundle source has already been processed.')
        if sum(j['status'] in ACTIVE for j in JOBS.values())>=QUEUE_CAPACITY:raise ValueError('Download queue is full')
        if any(j['filename']==filename and j['status'] in ACTIVE for j in JOBS.values()):raise ValueError('File already queued')
        if target and any(j.get('target') and all(j['target'].get(k)==target.get(k) for k in ('publisher','series','number')) and (j['status'] in ACTIVE or (j['status']=='complete' and not j.get('filed'))) for j in JOBS.values()):raise ValueError('Issue already queued or held for filing')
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
def pause(ident):
    with LOCK:
        j=JOBS.get(ident)
        if not j:raise ValueError('Download not found')
        if j['status']=='queued':j['status']='paused'
        elif j['status']=='downloading':j['status']='pausing'
        persist();return public(j)
def resume(ident):
    with LOCK:
        j=JOBS.get(ident)
        if not j or j['status']!='paused' or not j.get('url'):raise ValueError('Download is not paused')
        j.update(status='queued',error=None,finished=None);persist();Q.put(ident);return public(j)
def cancel(ident,clear=False):
    with LOCK:
        j=JOBS.get(ident)
        if not j:raise ValueError('Download not found')
        if j['status'] in ('queued','downloading','paused','pausing'):
            old=j['status'];j.update(status='cancelled',finished=time.time());j.pop('url',None)
            if clear:j['clear_hidden']=True
            if old in ('paused','queued'):(OUT/('.'+ident+'.part')).unlink(missing_ok=True)
            persist()
        return public(j)
def cancel_clear_queue():
    with LOCK:
        ids=[i for i,j in JOBS.items() if j['status'] in ('queued','downloading','paused','pausing')]
        for i in ids:cancel(i,clear=True)
        return len(ids)
def check_stop(j):
    if j['status']=='cancelled':raise InterruptedError()
    if j['status']=='pausing':raise PauseTransfer()
def filing_fields(result):
    if isinstance(result,dict):return {k:v for k,v in result.items() if k in ('filed','filename','location','error','bundle_result','collection_id','target','bundle_retry_signature','bundle_retry_at','bundle_retry_revision')}
    return dict(filed=True,filename=pathlib.Path(result).name,location=str(result),error=None)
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
        with LOCK:j.update(status='complete',finished=time.time(),**filing_fields(filed));persist()
    except Exception as e:
        with LOCK:j.update(status='complete',finished=time.time(),filed=False,error='Downloaded; unfiled: '+(str(e)[:140] if isinstance(e,ValueError) else 'could not verify or index file'));persist()
    return public(j)

def check_file(p,filename):
    with p.open('rb') as f:magic=f.read(512)
    ext=pathlib.Path(filename).suffix.lower()
    if ext=='.zip':
        if not zipfile.is_zipfile(p):raise ValueError('Bundle is not a valid ZIP archive')
    elif ext=='.cbz':
        if not zipfile.is_zipfile(p):raise ValueError('File is not a valid ZIP comic')
        with zipfile.ZipFile(p) as z:
            if not any(pathlib.Path(n).suffix.lower() in ('.jpg','.jpeg','.png','.webp','.gif','.avif','.bmp') for n in z.namelist()):raise ValueError('Archive contains no comic images')
    elif ext=='.cbr' and not magic.startswith(b'Rar!\x1a\x07'):raise ValueError('File is not a RAR comic')
    elif ext=='.cb7' and not magic.startswith(b'7z\xbc\xaf\x27\x1c'):raise ValueError('File is not a 7z comic')
    elif ext=='.cbt' and magic[257:262]!=b'ustar':raise ValueError('File is not a TAR comic')
    elif ext=='.pdf' and not magic.startswith(b'%PDF-'):raise ValueError('File is not a PDF')
def gc_transfer(url):
    return urllib.parse.urlsplit(str(url or '')).hostname in ('getcomics.org','www.getcomics.org')
def defer_provider_job(j,until):
    # Keep it queued and preserve the URL. A single worker should not send
    # another GC request until the shared cooldown has elapsed.
    j.update(status='queued',error=getcomics.pause_message(),provider_retry_at=until)
    persist()
    timer=threading.Timer(max(1,until-time.time()),Q.put,args=(j['id'],))
    timer.daemon=True;timer.start()
def wait_for_transfer_slot(j,not_before):
    # Called with LOCK held. Condition.wait releases it so pause/cancel and
    # queue reads stay responsive during the inter-transfer gap.
    while j['status']=='queued':
        remaining=not_before-time.monotonic()
        if not QUEUE_PAUSED and remaining<=0:return True
        QUEUE_GATE.wait(timeout=1 if QUEUE_PAUSED else min(1,remaining))
    return False

def worker():
    next_transfer_at=0.0
    while True:
        ident=Q.get();c=None;part=OUT/('.'+ident+'.part');j=None;attempted=False
        try:
            with LOCK:
                j=JOBS.get(ident)
                if not j or j['status']!='queued':continue
                if not wait_for_transfer_slot(j,next_transfer_at):continue
                pause=getcomics.pause_until() if gc_transfer(j.get('url')) else 0
                if pause>time.time():
                    defer_provider_job(j,pause);continue
                j.pop('provider_retry_at',None);j.update(status='downloading',error=None);persist()
            with LOCK:
                check_stop(j)
                url=j['url'];validator=j.get('resume_validator')
            offset=part.stat().st_size if part.is_file() and validator else 0
            if not offset:part.unlink(missing_ok=True)
            if offset>=LIMIT:raise ValueError('Partial file exceeds size limit')
            resp=None
            for _ in range(4):
                with LOCK:check_stop(j)
                if gc_transfer(url):getcomics.reserve_request(TRANSFER_DELAY_SECONDS)
                with LOCK:check_stop(j)
                attempted=True
                c,resp=connect(url,offset,validator) if offset else connect(url)
                if resp.status in (301,302,303,307,308):
                    loc=resp.getheader('Location');c.close();c=None
                    if not loc:raise ValueError('Invalid download redirect')
                    url=urllib.parse.urljoin(url,loc);continue
                break
            else:raise ValueError('Too many redirects')
            if resp.status==206 and offset:
                match=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',resp.getheader('Content-Range') or '')
                if not match or int(match[1])!=offset or int(match[2])>=int(match[3]):raise ValueError('Source returned an invalid resume range')
                total=int(match[3])
            elif resp.status==200:
                offset=0;part.unlink(missing_ok=True)
                length=resp.getheader('Content-Length');total=int(length) if length and length.isdigit() else None
            else:
                error=HTTPError(url,resp.status,'Download source unavailable',resp.headers,None)
                if gc_transfer(j.get('url')) and getcomics.should_pause(error):
                    getcomics.record_pause(error)
                    with LOCK:
                        check_stop(j)
                        # One naturally scheduled retry after the provider's
                        # cooldown, never a tight loop or a bypass attempt.
                        if j.get('provider_retries',0)<1:
                            j['provider_retries']=j.get('provider_retries',0)+1
                            defer_provider_job(j,getcomics.pause_until());continue
                raise ValueError('Download source returned HTTP '+str(resp.status))
            typ=(resp.getheader('Content-Type') or '').lower()
            if 'text/html' in typ or 'application/json' in typ:raise ValueError('Link is a web page, not a direct comic file')
            if total is not None and (total<=0 or total>LIMIT):raise ValueError('File exceeds download size limit')
            if shutil.disk_usage(OUT).free<(total or LIMIT)-offset+1024**3:raise ValueError('Not enough staging space')
            etag=resp.getheader('ETag');modified=resp.getheader('Last-Modified')
            valid=etag if etag and etag.startswith('"') and etag.endswith('"') else modified
            if valid and (len(valid)>300 or any(ord(ch)<32 for ch in valid)):valid=None
            with LOCK:
                check_stop(j);j.update(total=total,received=offset,resume_validator=valid or (validator if offset else None));persist()
            received=offset;last=0
            with part.open('ab' if offset else 'xb') as f:
                while True:
                    with LOCK:
                        check_stop(j)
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
                check_stop(j)
                dest=OUT/j['filename'];os.link(part,dest);part.unlink()
                j.update(status='filing' if j.get('target') else 'complete',total=received,finished=None if j.get('target') else time.time(),error=None,location=str(dest));j.pop('url',None);persist()
            if not j.get('target') and INBOX_COMPLETE_HANDLER:
                try:INBOX_COMPLETE_HANDLER()
                except Exception:pass # Saved transfer is still successful; scan will retry.
            if j.get('target'):
                try:
                    if not FILE_HANDLER:raise ValueError('Automatic filing unavailable')
                    filed=FILE_HANDLER(dest,j['target'])
                    with LOCK:
                        j.update(status='complete',finished=time.time(),**filing_fields(filed))
                        if j.get('origin')=='automatic':j.update(ntfy_status='pending',ntfy_next=0)
                        persist()
                except Exception as e:
                    with LOCK:j.update(status='complete',finished=time.time(),filed=False,error='Downloaded; unfiled: '+(str(e)[:140] if isinstance(e,ValueError) else 'could not verify or index file'),location=str(dest));persist()
        except getcomics.ProviderPaused:
            with LOCK:
                if j and j['status']=='downloading':defer_provider_job(j,getcomics.pause_until())
        except (InterruptedError,PauseTransfer):pass
        except (ValueError,OSError,http.client.HTTPException,ssl.SSLError,zipfile.BadZipFile) as e:
            with LOCK:
                if j and j['status'] not in ('cancelled','pausing','paused'):j.update(status='failed',finished=time.time(),error=str(e)[:180] if isinstance(e,ValueError) else 'Download failed; check the direct link')
                persist()
                if j and j.get('status')=='failed':refresh_bundle_blocks()
        except Exception:
            with LOCK:
                if j and j['status'] not in ('cancelled','pausing','paused'):j.update(status='failed',finished=time.time(),error='Download failed')
                persist()
        finally:
            if c:c.close()
            # Pace jobs after an attempted connection, including failures.
            # Idle time counts toward the gap; never delay the initial job.
            if attempted:next_transfer_at=time.monotonic()+TRANSFER_DELAY_SECONDS
            with LOCK:
                if j and j['status']=='pausing':
                    j.update(status='paused',received=part.stat().st_size if part.is_file() else 0);persist()
                if not j or j['status'] not in ('paused','queued','pausing'):
                    part.unlink(missing_ok=True)
                if j and j['status'] not in ('queued','downloading','paused','pausing'):
                    j.pop('url',None);j.pop('resume_validator',None);persist()
            Q.task_done()
def automatic_notification_due(j,now):
    return j.get('origin')=='automatic' and j.get('status')=='complete' and j.get('filed') is True and j.get('ntfy_status')=='pending' and j.get('ntfy_next',0)<=now

def send_automatic_notification(j,destination):
    target=j.get('target') or {}
    text=f"{target.get('series') or j.get('filename')} #{target.get('number') or '?'}"
    # The owner-designated ntfy topic; never include local paths, credentials or download URLs.
    body=(text+" filed successfully.").encode('utf-8')
    u=urllib.parse.urlsplit(destination['server'])
    connection=http.client.HTTPSConnection if u.scheme=='https' else http.client.HTTPConnection
    c=connection(u.hostname,port=u.port,timeout=8)
    try:
        c.request('POST',u.path.rstrip('/')+'/'+destination['topic'],body=body,headers={'Title':'Comicore: automatic download','Content-Type':'text/plain; charset=utf-8','Tags':'books','Priority':'default'})
        r=c.getresponse();r.read(2048)
        if not 200<=r.status<300:raise OSError('ntfy HTTP '+str(r.status))
    finally:c.close()

def automatic_notification_pass():
    with LOCK:
        pending=[dict(j) for j in JOBS.values() if automatic_notification_due(j,time.time())]
    for j in pending:
        # Read the persisted preference immediately before each send. Never
        # replay previously suppressed completions if the setting is enabled.
        destination=release_notifications.automatic_download_destination(j.get('finished'))
        if not destination:
            with LOCK:
                JOBS[j['id']].update(ntfy_status='suppressed')
                persist()
            continue
        try:
            send_automatic_notification(j,destination)
            with LOCK:
                JOBS[j['id']].update(ntfy_status='sent',ntfy_sent=time.time())
                persist()
        except (OSError,http.client.HTTPException):
            with LOCK:
                JOBS[j['id']].update(ntfy_next=time.time()+300)
                persist()

def notification_worker():
    while True:
        try:automatic_notification_pass()
        except Exception:
            # A notification problem must never stop the download worker.
            pass
        time.sleep(3)

_started=False
def start_workers():
    global _started
    with LOCK:
        if _started:return
        _started=True
        for j in sorted(JOBS.values(),key=lambda x:x['created']):
            if j['status']=='queued' and j.get('url'):Q.put(j['id'])
        threading.Thread(target=worker,daemon=True).start()
        threading.Thread(target=notification_worker,daemon=True,name='ntfy-auto-download').start()

