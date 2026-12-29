"""Durable, explicitly requested NZB missing-issue checks and bounded retries."""
import json, threading, time, uuid
import nzb

PLANS=nzb.DATA/'nzb-auto.json'
LOCK=threading.RLock()
MATCHER=None
SUBMITTER=None
MAX_ATTEMPTS=3
ACTIVE=('pending','checking','submitting','queued','retrying')
def key(t):return json.dumps([t['publisher'],t['series'],str(t['number'])],separators=(',',':'))
def load():return nzb.read(PLANS)
def save(data):nzb.save(PLANS,data)
def public(p):
    return {k:p.get(k) for k in ('id','target','state','mode','count','attempts','error','created','updated')}

def queue(targets,mode):
    if mode not in ('check','download'):raise ValueError('Choose Check or Download.')
    if not nzb.status()['enabled']:raise ValueError('NZB is disabled.')
    with LOCK:
        d=load();count=0
        for t in targets:
            k=key(t);old=d.get(k)
            if old and old['state'] in ACTIVE:continue
            if mode=='download' and old and old['state']=='complete':continue
            d[k]={'id':uuid.uuid4().hex,'target':t,'state':'pending','mode':mode,'count':0,'attempts':[],'error':None,'created':time.time(),'updated':time.time()}
            count+=1
        save(d)
    return {'queued':count,'message':f'{count} issue'+('s' if count!=1 else '')+' queued for NZB '+('matching.' if mode=='check' else 'automatic search.')}

def checks(pub='',series=''):
    with LOCK:
        return [public(p) for p in load().values() if (not pub or p['target']['publisher']==pub) and (not series or p['target']['series']==series)]

def virtual_jobs(pub=None,series=None):
    rows=[]
    for p in checks(pub or '',series or ''):
        if p['mode']!='download' or p['state'] not in ('pending','checking','retrying','submitting'):continue
        t=p['target']
        rows.append(dict(id=p['id'],filename=f"{t['series']} #{t['number']}",target=t,status='finding' if p['state'] in ('checking','submitting') else 'lookup_queued',source='nzb',origin='automatic',received=0,total=None,created=p['updated'],finished=None,error=None,filed=False,waiting_reason='Trying another matched NZB release.' if p['state']=='retrying' else 'Priority NZB download lookup.'))
    return rows

def cancel_all():
    with LOCK:
        d=load();n=0
        for p in d.values():
            if p['state'] in ACTIVE:
                p.update(state='cancelled',updated=time.time());n+=1
        save(d);return n

def change(k,identity,**updates):
    with LOCK:
        d=load();p=d.get(k)
        if not p or p['id']!=identity or p['state']=='cancelled':return False
        p.update(updates,updated=time.time());save(d);return True

def reconcile():
    jobs=nzb.jobs()
    with LOCK:
        d=load();changed=False
        for p in d.values():
            if p['state'] not in ('queued','submitting'):continue
            related=sorted([j for j in jobs if j.get('auto_plan_id')==p['id']],key=lambda j:j['created'],reverse=True)
            if p['state']=='submitting' and p['attempts']:
                related=[j for j in related if (j.get('target') or {}).get('nzb_release_id')==p['attempts'][-1]]
            if not related:
                # No repeat when the SAB acceptance might have been lost during a restart.
                if p['state']=='submitting' and time.time()-p['updated']>40:
                    p.update(state='failed',error='Submission could not be confirmed. Check SAB before trying again.',updated=time.time());changed=True
                continue
            j=related[0]
            if j['status'] in nzb.ACTIVE:
                if p['state']!='queued':p.update(state='queued',updated=time.time());changed=True
            elif j['status']=='complete' and j.get('filed'):
                p.update(state='complete',error=None,updated=time.time());changed=True
            elif j['status']=='cancelled':
                p.update(state='cancelled',updated=time.time());changed=True
            elif j['status']=='failed':
                if j.get('failure_kind')=='transfer' and len(p['attempts'])<MAX_ATTEMPTS:
                    p.update(state='retrying',error=None,updated=time.time());changed=True
                else:
                    p.update(state='failed',error=j.get('error') or 'Download failed.',updated=time.time());changed=True
        if changed:save(d)

def step(mode=None):
    reconcile()
    with LOCK:
        d=load();eligible=[(k,p) for k,p in d.items() if p['state'] in ('pending','retrying','checking') and (mode is None or p['mode']==mode)]
        if not eligible:return False
        k,p=min(eligible,key=lambda v:(v[1]['mode']!='download',v[1]['state']!='retrying',v[1]['created']))
        ident=p['id'];old_attempts=list(p['attempts'])
        if not change(k,ident,state='checking',error=None):return True
    try:
        candidates=MATCHER(p['target'],old_attempts)
        ids=[x['id'] for x in candidates if not nzb.blocked(x['id']) and x['id'] not in old_attempts]
        if not ids:
            change(k,ident,state='failed' if old_attempts else 'unmatched',count=0,error='No other verified, unblocked NZB release.')
            return True
        if p['mode']=='check':
            change(k,ident,state='matched',count=len(ids),error=None);return True
        if len(old_attempts)>=MAX_ATTEMPTS:
            change(k,ident,state='failed',error='Automatic retry limit reached.');return True
        # Persist the chosen release before the external submission.
        if not change(k,ident,state='submitting',count=len(ids),attempts=old_attempts+[ids[0]]):return True
        job=SUBMITTER(p['target'],ids[0],ident)
        if not change(k,ident,state='queued',error=None):
            try:nzb.control(job['id'],'cancel')
            except ValueError:pass
    except ValueError as e:
        change(k,ident,state='failed',error=str(e)[:180])
    except Exception:
        change(k,ident,state='failed',error='Unable to confirm the NZB search or submission.')
    return True

def loop():
    while True:
        try:
            # Explicit download requests and retries take precedence over bulk metadata lookups.
            if not step('download'):
                if not scan_step():step('check')
                else:reconcile()
        except Exception:pass
        time.sleep(3)

SCANS=nzb.DATA/'nzb-series-scans.json'
SCANNER=None
def scan_key(pub,series):return json.dumps([pub,series],separators=(',',':'))
def scan_info(pub,series):
    with LOCK:
        x=nzb.read(SCANS).get(scan_key(pub,series),{})
        return {k:x.get(k) for k in ('state','offset','more','updated','issues','error','pages')}

def queue_scan(pub,series):
    if not nzb.status()['enabled']:raise ValueError('NZB is disabled.')
    k=scan_key(pub,series)
    with LOCK:
        data=nzb.read(SCANS);old=data.get(k,{})
        if old.get('state') in ('pending','scanning'):return {'message':'NZB scan already running.'}
        continuation=bool(old.get('more')) and int(old.get('offset') or 0)>0
        data[k]={'publisher':pub,'series':series,'state':'pending','offset':int(old.get('offset') or 0) if continuation else 0,'more':True,'pages':0,'issues':old.get('issues',{}) if continuation else {},'updated':time.time(),'error':None}
        nzb.save(SCANS,data)
    return {'message':'NZB series scan queued.'}

def scan_step():
    with LOCK:
        data=nzb.read(SCANS)
        pending=[(k,x) for k,x in data.items() if x['state'] in ('pending','scanning')]
        if not pending:return False
        k,x=min(pending,key=lambda a:a[1]['updated'])
        x.update(state='scanning',updated=time.time());nzb.save(SCANS,data)
    try:
        result=SCANNER(x['publisher'],x['series'],x['offset'])
        with LOCK:
            data=nzb.read(SCANS);cur=data[k]
            for item in result['items']:
                n=item['number'];years=cur['issues'].setdefault(n,[])
                if str(item['year']) not in years:years.append(str(item['year']))
            cur.update(offset=x['offset']+60,pages=x['pages']+1,more=bool(result['more']),updated=time.time(),error=None)
            if not cur['more'] or cur['pages']>=5:cur['state']='complete'
            nzb.save(SCANS,data)
    except Exception as e:
        with LOCK:
            data=nzb.read(SCANS);data[k].update(state='failed',updated=time.time(),error=str(e)[:160] if isinstance(e,ValueError) else 'NZB scan unavailable.');nzb.save(SCANS,data)
    return True
