"""Optional Newznab discovery and isolated SABnzbd transfers.

Only explicit selections are submitted. Secrets stay server-side; public results
contain neither download URLs nor API keys.
"""
import email.utils, hashlib, json, os, pathlib, re, shutil, tempfile, threading, time, urllib.parse, urllib.request, uuid, xml.etree.ElementTree as ET
import downloads

DATA=pathlib.Path(__file__).resolve().parent/'data'
CONFIG=DATA/'nzb-config.json'
HISTORY=DATA/'nzb-jobs.json'
BLOCKLIST=DATA/'nzb-blocklist.json'
SEARCH_LOCK=threading.Lock()
NEXT_SEARCH=0.0
COMPLETED=pathlib.Path(os.environ.get('COMICS_SAB_COMPLETED','/sab-completed'))
REMOTE_ROOT=os.environ.get('COMICS_SAB_REMOTE_ROOT','/downloads')
LOCK=threading.RLock()
CACHE={}
ACTIVE=('queued','downloading','paused','filing')
FILE_HANDLER=None

def read(path):
    try:return json.loads(path.read_text())
    except FileNotFoundError:return {}

def save(path,data):
    fd,tmp=tempfile.mkstemp(dir=DATA,prefix='.'+path.name+'-')
    try:
        with os.fdopen(fd,'w') as f:json.dump(data,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def status():
    c=read(CONFIG)
    return {'enabled':bool(c.get('enabled')),'indexer_url':c.get('indexer_url',''),'sab_url':c.get('sab_url',''),'indexer_configured':bool(c.get('indexer_key')),'sab_configured':bool(c.get('sab_key')),'category':c.get('category','comicore')}

def clean_url(value,https=False):
    if not isinstance(value,str) or len(value)>500 or any(ord(x)<33 for x in value):raise ValueError('Enter a valid service URL.')
    u=urllib.parse.urlsplit(value.rstrip('/'))
    if u.scheme not in (('https',) if https else ('http','https')) or not u.hostname or u.username or u.password or u.query or u.fragment:raise ValueError('Enter a valid service URL without credentials or query parameters.')
    if https and u.port not in (None,443):raise ValueError('Use HTTPS on port 443 for the indexer.')
    return u.geturl()

def configure(d):
    with LOCK:
        c=read(CONFIG)
        c['enabled']=bool(d.get('enabled',c.get('enabled',False)))
        for k,secure in [('indexer_url',True),('sab_url',False)]:
            if k in d:c[k]=clean_url(d[k],secure) if d[k] else ''
        for k in ('indexer_key','sab_key'):
            if d.get(k):
                if not isinstance(d[k],str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,160}',d[k]):raise ValueError('Invalid API key format.')
                c[k]=d[k]
        if 'category' in d:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',str(d['category'])):raise ValueError('Invalid SAB category.')
            c['category']=d['category']
        if c['enabled'] and not all(c.get(k) for k in ('indexer_url','indexer_key','sab_url','sab_key')):raise ValueError('Complete both service connections before enabling NZB.')
        save(CONFIG,c)
        CACHE.clear()
    return status()

def endpoint(base):
    return base if base.endswith('/api') else base+'/api'

def request_indexer(c,params=None,link=None,limit=8*1024*1024):
    global NEXT_SEARCH
    url=link or endpoint(c['indexer_url'])+'?'+urllib.parse.urlencode(dict(params or {},apikey=c['indexer_key']))
    origin=urllib.parse.urlsplit(c['indexer_url'])
    u=urllib.parse.urlsplit(url)
    if (u.scheme,u.hostname,u.port or 443)!=('https',origin.hostname,origin.port or 443) or u.username or u.password:
        raise ValueError('The indexer returned an unexpected download host.')
    try:
        conn,reply=downloads.connect(url)
        try:
            if reply.status==429:
                try:delay=max(60,int(reply.getheader('Retry-After') or 60))
                except ValueError:delay=300
                NEXT_SEARCH=max(NEXT_SEARCH,time.monotonic()+delay)
                raise ValueError('Indexer requested a pause. Retry later.')
            if reply.status!=200:raise ValueError('The NZB indexer is temporarily unavailable.')
            payload=reply.read(limit+1)
            if len(payload)>limit:raise ValueError('Indexer response too large.')
            return payload
        finally:conn.close()
    except (OSError,TimeoutError):raise ValueError('The NZB indexer did not respond.')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def sab(c,mode,params=None,body=None,content_type=None):
    if not c.get('sab_key') or not c.get('sab_url'):raise ValueError('Configure SABnzbd in Settings.')
    url=endpoint(c['sab_url'])+'?'+urllib.parse.urlencode(dict(params or {},mode=mode,apikey=c['sab_key'],output='json'))
    req=urllib.request.Request(url,data=body,headers={'Content-Type':content_type} if content_type else {})
    try:
        with urllib.request.build_opener(NoRedirect(),urllib.request.ProxyHandler({})).open(req,timeout=12) as resp:
            raw=resp.read(4*1024*1024+1)
            if len(raw)>4*1024*1024:raise ValueError('SABnzbd response too large.')
            data=json.loads(raw)
            if data.get('status') is False or data.get('error'):raise ValueError('SABnzbd rejected the request. Check its settings.')
            return data
    except Exception:raise ValueError('SABnzbd did not confirm the request. Check its URL, API key and setup.')

def test():
    c=read(CONFIG)
    result={'indexer':False,'sab':False}
    if c.get('indexer_url') and c.get('indexer_key'):
        try:
            root=ET.fromstring(request_indexer(c,{'t':'caps'}))
            result['indexer']=root.tag.rsplit('}',1)[-1]=='caps' and any(x.get('id')=='7030' for x in root.iter())
        except Exception:pass
    if c.get('sab_url') and c.get('sab_key'):
        try:result['sab']='queue' in sab(c,'queue',{'limit':1})
        except Exception:pass
    return result

def parse_title(raw):
    # Two well-defined single-issue conventions; never infer a volume/range as one issue.
    if re.search(r'\b(?:omnibus|collection|bundle|tpb|pack|compendium)\b',raw,re.I):return None
    dotted=re.match(r'^([A-Za-z0-9. &]+)-(.+?)\.No\.(\d{1,5}(?:\.\d{1,2})?)\.((?:19|20)\d{2})(?:\.|$)',raw,re.I)
    hint=''
    if dotted:
        hint=dotted[1].replace('.',' ').strip()
        aliases={'marvel comics':'Marvel','dc':'DC Comics','image':'Image Comics','titan':'Titan Comics','dark horse':'Dark Horse Comics'}
        hint=aliases.get(hint.casefold(),hint)
        name=dotted[2].replace('.',' ').strip(' ._-');number=dotted[3];year=dotted[4]
    else:
        m=re.search(r'\s+(?:#\s*)?(\d{1,5}(?:\.\d{1,3})?)\s*[\[(]((?:19|20)\d{2})[\])]',raw)
        if not m:return None
        name=raw[:m.start()].strip(' ._-');number=m[1];year=m[2]
    if not name or len(name)>180 or re.search(r'\d\s*[-–]\s*$',name):return None
    # Infinity Comic is Marvel's branded digital series format.
    if not hint and re.search(r'\bInfinity[ ._-]+Comic$',name,re.I):hint='Marvel'
    number=str(int(number)) if '.' not in number else str(float(number)).rstrip('0').rstrip('.')
    return name,number,year,hint

def blocked(ident):
    return ident in read(BLOCKLIST)

def block(ident,reason):
    if not re.fullmatch(r'[a-f0-9]{32}',str(ident or '')):return
    with LOCK:
        data=read(BLOCKLIST)
        if ident not in data:data[ident]={'reason':str(reason)[:180],'at':time.time()};save(BLOCKLIST,data)

def backfill_blocklist():
    with LOCK:
        for j in read(HISTORY).values():
            if j.get('sab_terminal') and j.get('status')=='failed' and not str(j.get('error','')).startswith('Import held:'):
                block((j.get('target') or {}).get('nzb_release_id'),j.get('error','SAB transfer failed'))

def search(term='',offset=0):
    c=read(CONFIG)
    if not c.get('enabled'):raise ValueError('Enable NZB in Settings first.')
    term=str(term).strip()[:180]
    params={'t':'search','cat':'7030','limit':60,'offset':max(0,min(5000,int(offset))),'o':'xml'}
    if term:params['q']=term
    global NEXT_SEARCH
    with SEARCH_LOCK:
        delay=max(0,NEXT_SEARCH-time.monotonic())
        if delay>15:raise ValueError('Indexer requested a pause. Retry later.')
        time.sleep(delay)
        try:root=ET.fromstring(request_indexer(c,params))
        finally:NEXT_SEARCH=max(NEXT_SEARCH,time.monotonic()+2.5)

    if root.tag.rsplit('}',1)[-1]=='error':raise ValueError('The indexer rejected the search.')
    now=time.time();items=[];seen=set()
    with LOCK:
        for k in list(CACHE):
            if CACHE[k]['expires']<now:CACHE.pop(k)
        for item in root.findall('.//item'):
            raw=(item.findtext('title') or '').strip()[:400]
            match=parse_title(raw)
            enc=item.find('enclosure')
            link=(enc.get('url') if enc is not None else None) or item.findtext('link')
            guid=item.findtext('guid') or raw
            if not match or not link:continue
            u=urllib.parse.urlsplit(link);base=urllib.parse.urlsplit(c['indexer_url'])
            if (u.scheme,u.hostname,u.port or 443)!=('https',base.hostname,443):continue
            token=hashlib.sha256((guid+'\0'+raw).encode()).hexdigest()[:32]
            if token in seen:continue
            seen.add(token)
            attrs={a.get('name'):a.get('value') for a in item if a.tag.rsplit('}',1)[-1]=='attr'}
            categories=[a.get('value') for a in item if a.tag.rsplit('}',1)[-1]=='attr' and a.get('name')=='category']
            if categories and '7030' not in categories:continue
            try:size=int(attrs.get('size') or (enc.get('length') if enc is not None else 0) or 0)
            except (TypeError,ValueError):size=0
            try:listed=email.utils.parsedate_to_datetime(item.findtext('pubDate')).timestamp()
            except Exception:listed=0
            title,number,year,publisher=match
            result=dict(id=token,title=title,number=number,year=year,publisher=publisher,release=raw,size=max(0,size),listed=listed,blocked=blocked(token))
            CACHE[token]=dict(result=result,link=link,expires=now+900)
            items.append(result)
    return {'items':items,'offset':params['offset'],'more':len(root.findall('.//item'))>=60}

def jobs():
    with LOCK:return [dict(j) for j in read(HISTORY).values() if not j.get('hidden')]

def has_job(ident):
    with LOCK:return ident in read(HISTORY)

def target_registered(target):
    with LOCK:return any(j.get('target')==target and j.get('status')=='filing' for j in read(HISTORY).values())

def cached_results():
    with LOCK:
        now=time.time()
        return [dict(x['result']) for x in CACHE.values() if x.get('expires',0)>now]

def selected(ident):
    with LOCK:
        x=CACHE.get(ident)
        if not x or x['expires']<time.time():raise ValueError('Search again before selecting a release.')
        return dict(x['result'])

def submit(ident,target,auto_plan_id=None):
    c=read(CONFIG)
    if not c.get('enabled'):raise ValueError('Enable NZB in Settings first.')
    if blocked(ident):raise ValueError('This release is blocklisted because SAB reported a genuine download failure.')
    with LOCK:
        entry=CACHE.get(ident)
        if not entry or entry['expires']<time.time():raise ValueError('Search again before selecting a release.')
        h=read(HISTORY)
        if any(j.get('target')==target and j['status'] in (*ACTIVE,'complete') for j in h.values()):raise ValueError('Issue is already queued or filed.')
        if sum(j['status'] in ACTIVE for j in h.values())>=30:raise ValueError('NZB queue is full.')
        link=entry['link'];result=entry['result']
    # Retrieve only the explicitly selected NZB document; never expose its URL to the frontend or SAB history.
    payload=request_indexer(c,link=link)
    try:
        xml=ET.fromstring(payload)
        if xml.tag.rsplit('}',1)[-1]!='nzb' or not any(x.tag.rsplit('}',1)[-1]=='file' for x in xml.iter()):raise ValueError()
    except Exception:raise ValueError('Indexer did not return a valid NZB document.')
    jid=uuid.uuid4().hex
    name=re.sub(r'[^A-Za-z0-9 ._-]','_',f"{result['title']} {result['number']} ({result['year']})")[:150]
    boundary='comicore-'+uuid.uuid4().hex
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="nzbfile"; filename="{name}.nzb"\r\nContent-Type: application/x-nzb\r\n\r\n').encode()+payload+(f'\r\n--{boundary}--\r\n').encode()
    with LOCK:
        h=read(HISTORY)
        if any(j.get('target')==target and j['status'] in (*ACTIVE,'complete') for j in h.values()):raise ValueError('Issue is already queued or filed.')
        res=sab(c,'addfile',{'cat':c.get('category','comicore'),'nzbname':name,'priority':0,'pp':3},body,'multipart/form-data; boundary='+boundary)
        ids=res.get('nzo_ids') or []
        if len(ids)!=1:raise ValueError('SABnzbd did not return a single queue ID.')
        job=dict(id=jid,sab_id=str(ids[0]),filename=name,status='queued',created=time.time(),received=0,total=result['size'] or None,finished=None,error=None,filed=False,source='nzb',origin='automatic' if auto_plan_id else 'manual',target=target,auto_plan_id=auto_plan_id)
        h[jid]=job;save(HISTORY,h)
        return job

def control(ident,action):
    c=read(CONFIG)
    with LOCK:
        h=read(HISTORY);j=h.get(ident)
        if not j or j['status'] not in ('queued','downloading','paused'):raise ValueError('NZB transfer is not cancellable.')
        if action=='cancel':
            sab(c,'queue',{'name':'delete','value':j['sab_id'],'del_files':0})
            j.update(status='cancelled',finished=time.time(),hidden=True)
        elif action in ('pause','resume'):
            sab(c,'queue',{'name':action,'value':j['sab_id']})
            j['status']='paused' if action=='pause' else 'queued'
        else:raise ValueError('Unknown transfer action.')
        save(HISTORY,h);return j

def import_completed(j,slot):
    if not FILE_HANDLER:raise ValueError('Importer unavailable.')
    remote=pathlib.PurePosixPath(str(slot.get('storage','')))
    root=pathlib.PurePosixPath(REMOTE_ROOT)
    try:relative=remote.relative_to(root)
    except ValueError:raise ValueError('SAB completed folder is outside the configured import root.')
    if '..' in relative.parts or not relative.parts:raise ValueError('Unsafe completed folder.')
    folder=COMPLETED.joinpath(*relative.parts)
    if not folder.exists() or folder.is_symlink() or COMPLETED.resolve() not in folder.resolve().parents:raise ValueError('Completed files are not mounted in Comicore.')
    entries=[folder] if folder.is_file() else list(folder.rglob('*'))
    files=[x for x in entries if x.is_file() and not x.is_symlink() and folder.resolve() in x.resolve().parents and x.suffix.lower() in ('.cbz','.cbr','.cb7','.cbt','.pdf')]
    if folder.is_file():files=[folder] if folder.suffix.lower() in ('.cbz','.cbr','.cb7','.cbt','.pdf') else []
    if len(files)!=1:raise ValueError('Expected one comic archive; files retained in SAB.')
    src=files[0]
    if src.stat().st_size>downloads.LIMIT:raise ValueError('Archive exceeds Comicore import limit.')
    stage=downloads.OUT/('nzb-'+j['id']+src.suffix.lower())
    if stage.exists():raise ValueError('Held import staging file already exists.')
    try:
        with src.open('rb') as f,stage.open('xb') as out:shutil.copyfileobj(f,out,1024*1024);out.flush();os.fsync(out.fileno())
        dest=FILE_HANDLER(stage,j['target'])
        return dest
    except Exception:
        # Retain the original SAB files; only clean up our own staged copy.
        if stage.is_file():stage.unlink()
        raise

def poll_once():
    # SAB keeps jobs in History while repairing/unpacking. Only terminal
    # Completed/Failed outcomes are terminal in Comicore. Recover older false
    # failures from their existing SAB history without resubmission.
    def pending(j):
        return j['status'] in ACTIVE or (j['status']=='failed' and j.get('error')=='SABnzbd reported a failed transfer.' and not j.get('sab_terminal'))
    with LOCK:
        h=read(HISTORY);active=[j for j in h.values() if pending(j)]
    if not active:return
    c=read(CONFIG);q={x['nzo_id']:x for x in sab(c,'queue',{'limit':200}).get('queue',{}).get('slots',[])}
    done={x['nzo_id']:x for x in sab(c,'history',{'limit':200}).get('history',{}).get('slots',[])}
    for j in active:
        item=q.get(j['sab_id']);finished=done.get(j['sab_id'])
        with LOCK:
            h=read(HISTORY);current=h.get(j['id'])
            if not current or not pending(current):continue
            if item:
                try:total=int(float(item.get('mb',0))*1048576);remaining=int(float(item.get('mbleft',0))*1048576)
                except (TypeError,ValueError):total=0;remaining=0
                state=str(item.get('status','')).lower()
                current.update(status='paused' if state=='paused' else 'downloading' if state=='downloading' else 'queued',total=total or current['total'],received=max(0,total-remaining),error=None,waiting_reason=None)
                save(HISTORY,h);continue
            if not finished:continue
            state=str(finished.get('status','')).strip().lower()
            try:
                received=max(0,int(finished.get('downloaded') or current.get('received') or 0))
                total=max(received,int(finished.get('bytes') or current.get('total') or 0))
            except (TypeError,ValueError):received=current.get('received',0);total=current.get('total')
            if state=='failed':
                reason=str(finished.get('fail_message') or 'SABnzbd reported a failed transfer.')
                reason=re.sub(r'https?://\S+','',reason).strip(' -')[:180]
                current.update(status='failed',error=reason,finished=time.time(),received=received,total=total,sab_terminal=True,failure_kind='transfer',waiting_reason=None)
                block((current.get('target') or {}).get('nzb_release_id'),reason)
                save(HISTORY,h);continue
            if state!='completed':
                current.update(status='filing',error=None,received=received,total=total,waiting_reason='SABnzbd is verifying or unpacking the archive.',finished=None)
                save(HISTORY,h);continue
            current.update(status='filing',error=None,received=received,total=total,waiting_reason='Importing the completed archive.',finished=None)
            save(HISTORY,h)
        try:
            dest=import_completed(current,finished)
            update=dict(status='complete',filed=True,filename=dest.name,location=str(dest),received=dest.stat().st_size,total=dest.stat().st_size,error=None,finished=time.time(),waiting_reason=None,sab_terminal=True)
        except Exception as e:
            reason=str(e)[:180] if isinstance(e,ValueError) else 'Unable to verify or index the archive.'
            update=dict(status='failed',error='Import held: '+reason+' Original files remain in SAB.',finished=time.time(),waiting_reason=None,sab_terminal=True,failure_kind='import')
        with LOCK:
            h=read(HISTORY);h[j['id']].update(update);save(HISTORY,h)

def loop():
    backfill_blocklist()
    while True:
        try:poll_once()
        except Exception:pass
        time.sleep(4)
