"""Offline GCD snapshot metadata (CC BY-SA 4.0, https://www.comics.org/)."""
import sqlite3,pathlib,re,time,datetime
import comicvine as cv
BASE=pathlib.Path(__file__).resolve().parent
INDEX=BASE/'data'/'gcd-local-index.sqlite3'
SNAPSHOT='2026-12-15'
SOURCE='Grand Comics Database (local)'
CONTINUATIONS={19752:[11289,11295,11294,11292,11293]}
def ready():return INDEX.is_file()
def conn():
    c=sqlite3.connect('file:'+str(INDEX)+'?mode=ro&immutable=1',uri=True,timeout=2)
    c.row_factory=sqlite3.Row;c.execute('PRAGMA trusted_schema=OFF');return c
def publisher(v):
    k=cv.publisher(v)
    return {'idw':'idwpublishing','titan':'titancomics','archie':'archiecomics','fantagraphicsbooks':'fantagraphics','vizmedia':'viz','dynamite':'dynamiteentertainment','madcave':'madcavestudios'}.get(k,k)
def valid_date(v):
    if not v:return None
    try:return datetime.date.fromisoformat(str(v)).isoformat()
    except (ValueError,TypeError):return None
def series_identity(pub,series,canonical=None,c=None):
    title,year=cv.clean_series(series)
    if not year or not title or len(title)>150:return None
    if canonical:
        if publisher(canonical['publisher']['name'])!=publisher(pub):return None
        title=canonical['name'];year=int(canonical['start_year'])
    own=c is None;c=c or conn()
    try:
        if (canonical and canonical['id']==19752) or (publisher(pub)=='rebellion' and cv.norm(title)=='2000ad' and year==1977):
            ids=CONTINUATIONS[19752]
            rows=c.execute('SELECT * FROM series WHERE id IN (?,?,?,?,?)',ids).fetchall()
            return (title,year,rows) if set(r['id'] for r in rows)==set(ids) else None
        candidates=c.execute('SELECT * FROM series WHERE publisher_key=? AND normalized=? AND year=? AND year_uncertain=0',(publisher(pub),cv.norm(title),year)).fetchall()
        return (title,year,candidates) if len(candidates)==1 else None
    finally:
        if own:c.close()
def issue_numbers(raw):
    if str(raw or '').strip() in ('1/2','½'):return ('0.5',None)
    # GCD prints the run number followed by an optional legacy number.
    # Do not parse edition labels, ranges or arbitrary parenthetical text.
    m=re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)(?:\s*\(([0-9]+)\))?',str(raw or '').strip())
    return (cv.number(m[1]),cv.number(m[2])) if m else (None,None)

def catalog_number_rows(rows):
    # GCD can record a misprinted issue number alongside its actual number,
    # e.g. two #5 entries, one numbered 5 (4). Use the distinct alternate
    # only where the primary is duplicated and that alternate is unoccupied.
    parsed=[(r,*issue_numbers(r['number'])) for r in rows]
    counts={}
    for _,n,_ in parsed:
        if n:counts[n]=counts.get(n,0)+1
    alternate_counts={}
    for _,n,a in parsed:
        if n and a and counts.get(n,0)>1 and a not in counts:alternate_counts[a]=alternate_counts.get(a,0)+1
    return [(r,a if n and a and counts.get(n,0)>1 and alternate_counts.get(a)==1 else n,a) for r,n,a in parsed]

def number_aliases(pairs,catalog):
    values={}
    for primary,legacy in pairs:
        if legacy and legacy!=primary:values.setdefault(legacy,set()).add(primary)
    return {legacy:next(iter(primary)) for legacy,primary in values.items() if len(primary)==1 and legacy not in catalog}

def gaps(pub,series,rows,canonical=None,c=None):
    if not ready():return None
    own=c is None;c=c or conn()
    try:
        match=series_identity(pub,series,canonical,c)
        if not match:return None
        title,year,volumes=match;ids=[r['id'] for r in volumes]
        data=c.execute('SELECT id,number,title,key_date,on_sale_date,on_sale_uncertain,volume FROM issue WHERE series_id IN ('+','.join('?' for _ in ids)+')',ids).fetchall()
        if not data:return None
        catalog={};unknown=0;pairs=[]
        for r,n,legacy in catalog_number_rows(data):
            if n is None or n in catalog:unknown+=1;continue
            catalog[n]=r;pairs.append((n,legacy))
        aliases=number_aliases(pairs,catalog)
        have=set();unknown_local=0
        for row in rows:
            ident=cv.identity(row,{})
            n=aliases.get(ident[3],ident[3]) if ident else None
            if n not in catalog:unknown_local+=1;continue
            # If an issue's real year differs materially, preserve it as unresolved.
            r=catalog[n];date=valid_date(r['on_sale_date']) or valid_date(r['key_date'])
            if date and ident[4] and abs(ident[4]-int(date[:4]))>1:unknown_local+=1;continue
            have.add(n)
        expected=int(canonical.get('count_of_issues') or 0) if canonical else 0
        current=any(r['current'] for r in volumes)
        # Current volumes are only known up to the dated snapshot; do not label them fully verified without a compatible live count.
        unknown+=abs(expected-len(catalog)) if expected else int(current)
        declared=sum(int(r['issue_count'] or 0) for r in volumes)
        if declared>len(data):unknown+=declared-len(data)
        missing=[{'number':n,'title':r['title'] or '', 'date':valid_date(r['key_date']), 'store_date':valid_date(r['on_sale_date']) if not r['on_sale_uncertain'] else None,'source_url':'https://www.comics.org/issue/'+str(r['id'])+'/'} for n,r in catalog.items() if n not in have]
        missing.sort(key=lambda x:float(x['number']))
        return {'state':'matched','provider':SOURCE,'snapshot':SNAPSHOT,'volume':title,'year':year,'catalog_total':len(catalog),'owned':len(have),'owned_numbers':sorted(have,key=float),'unknown_local':unknown_local,'unknown_catalog':unknown,'missing':missing,'canonical_count':expected or None,'gcd_ids':ids,'number_aliases':aliases,'expires':int(time.time())+86400}
    finally:
        if own:c.close()

# Exact, publisher-confirmed source labels for catalog titles that omit
# franchise branding. No general fuzzy matching or guessed publisher.
# Distributor listing: https://prhcomics.com/book/?isbn=76156801494500211
VERIFIED_RELEASE_ALIASES={
    # Distributor confirms the short issue title, full series title and publisher.
    # https://prhcomics.com/book/?isbn=76156801606200411
    'mastersoftheuniversegenesis':
        ('darkhorsecomics','Dark Horse Comics',2026,239563,'hemanandthemastersoftheuniversegenesis'),
    'minorthreatswelcometotwilightvillainsandvignettes':
        ('darkhorsecomics','Dark Horse Comics',2026,241646,'welcometotwilightvillainsandvignettes'),
}
def verified_release_publisher(title,year,keys=()):
    alias=VERIFIED_RELEASE_ALIASES.get(cv.title_key(title))
    if not alias or int(year)!=alias[2]:return None
    known={publisher(k) for k in keys if k}
    return alias[1] if not known or known=={alias[0]} else None

def release_title_volumes(c,key,title,year,current=False):
    # GCD sometimes records the cover title as a parenthetical alternate,
    # e.g. Gunslinger (Gunslinger Spawn). Accept only a complete alternate
    # title that extends the base title, never a substring or arbitrary suffix.
    titles=list(dict.fromkeys(cv.norm(t) for t in cv.series_aliases(title) if cv.norm(t)))
    title_keys={cv.title_key(t) for t in cv.series_aliases(title)}
    if not titles:return []
    clause=' AND current=1' if current else ''
    exact=c.execute('SELECT * FROM series WHERE publisher_key=? AND normalized IN ('+','.join('?' for _ in titles)+') AND year_uncertain=0 AND year<=?'+clause,(key,*titles,int(year))).fetchall()
    rows={r['id']:r for r in exact}
    alias=VERIFIED_RELEASE_ALIASES.get(cv.title_key(title))
    if alias and key==alias[0] and int(year)==alias[2]:
        v=c.execute("SELECT * FROM series WHERE id=? AND publisher_key=? AND normalized=? AND year=? AND year_uncertain=0"+clause,(alias[3],key,alias[4],alias[2])).fetchone()
        if v:rows[v['id']]=v
    # Publisher-confirmed aliases, scoped to a specific catalog series and year.
    # https://imagecomics.com/comics/series/deadly-tales-of-the-gunslinger-spawn
    if key=='image' and cv.title_key(title)=='deadlytalesofthegunslingerspawn' and int(year)>=2024:
        alternate=c.execute("SELECT * FROM series WHERE id=? AND publisher_key=? AND normalized=? AND year=2024 AND year_uncertain=0"+clause,(218881,key,'deadlytalesofthegunslinger')).fetchone()
        if alternate:rows[alternate['id']]=alternate
    for alias in titles:
        if len(alias)<5:continue
        candidates=c.execute("SELECT * FROM series WHERE publisher_key=? AND year_uncertain=0 AND year<=? AND name LIKE '%(%)' AND normalized LIKE ?"+clause,(key,int(year),'%'+alias)).fetchall()
        for v in candidates:
            parts=re.fullmatch(r'(.+?)\s*\(([^()]+)\)\s*',v['name'])
            if not parts:continue
            base,alternate=map(cv.title_key,parts.groups())
            if alternate in title_keys and base and alternate.startswith(base) and alternate!=base:
                rows[v['id']]=v
    return list(rows.values())

def release_match(title, number, release_year, publisher_keys, c=None):
    """Identify one dated issue in the offline GCD snapshot; never fabricate CV IDs."""
    if not ready() or not title or not cv.number(number):return None
    keys={publisher(p) for p in publisher_keys if p}
    if not keys:return None
    own=c is None;c=c or conn()
    try:
        matches={}
        for key in keys:
            volumes=release_title_volumes(c,key,title,release_year)
            for v in volumes:
                for i in c.execute("SELECT * FROM issue WHERE series_id=?",(v['id'],)):
                    if cv.number(number) not in issue_numbers(i['number']):continue
                    dates=[valid_date(i['key_date'])]
                    if not i['on_sale_uncertain']:dates.append(valid_date(i['on_sale_date']))
                    if not any(d and int(d[:4])==int(release_year) for d in dates):continue
                    matches[i['id']]={'issue_id':i['id'],'series_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year'],'number':cv.number(i['number']),'source_url':'https://www.comics.org/issue/'+str(i['id'])+'/','snapshot':SNAPSHOT}
        return next(iter(matches.values())) if len(matches)==1 else None
    finally:
        if own:c.close()

def release_count(item):
    # Count unique base issue records, not the printed (possibly legacy) number.
    if not ready():return None
    exact=item.get('gcd_metadata') or {}
    pub=item.get('publisher') or exact.get('publisher')
    if not pub:return None
    num=cv.number(item['number'])
    if not num:return None
    listed=datetime.datetime.fromtimestamp(item['listed'],datetime.timezone.utc).date()
    match=[]
    with conn() as c:
        if exact:
            volumes=c.execute('SELECT * FROM series WHERE id=?',(exact['series_id'],)).fetchall()
        else:
            if not num.isdigit() or int(num)<=1:return None
            volumes=release_title_volumes(c,publisher(pub),item['title'],item['year'],current=True)
        for v in volumes:
            numbers=set();observed=False;previous=False
            for r in c.execute('SELECT number,key_date,on_sale_date,on_sale_uncertain FROM issue WHERE series_id=?',(v['id'],)):
                m=re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)(?:\s*\(([0-9]+)\))?',str(r['number']).strip())
                if not m:continue
                primary=cv.number(m[1]);aliases={primary,cv.number(m[2])};numbers.add(primary)
                if num in aliases:observed=True
                if num.isdigit() and str(int(num)-1) in aliases:
                    date=valid_date(r['on_sale_date']) if not r['on_sale_uncertain'] else None
                    date=date or valid_date(r['key_date'])
                    if date and 0<=(listed-datetime.date.fromisoformat(date)).days<=120:previous=True
            if numbers and (exact or previous):
                match.append({'count':len(numbers)+(0 if observed or exact else 1),'estimated':bool(v['current'] or not exact),'provider':'GCD snapshot '+SNAPSHOT+(' + recent listing' if not exact else ''),'gcd_id':v['id'],'title':v['name'],'publisher':v['publisher'],'start_year':v['year']})
    return match[0] if len(match)==1 else None


def registered_gaps(value,rows,recent=None):
    # Explicit GCD series ID is scoped and validated separately from CV.
    with conn() as c:
        v=c.execute('SELECT * FROM series WHERE id=?',(value['gcd_id'],)).fetchone()
        if not v or cv.norm(v['name'])!=cv.norm(value['title']) or publisher(v['publisher'])!=publisher(value['publisher']) or v['year']!=value['start_year']:return {'state':'unmatched'}
        catalog={};pairs=[]
        for r,num,legacy in catalog_number_rows(c.execute('SELECT * FROM issue WHERE series_id=?',(v['id'],)).fetchall()):
            if not num:continue
            pairs.append((num,legacy))
            if num in catalog:continue
            catalog[num]={'number':num,'title':r['title'] or '','date':valid_date(r['key_date']),'store_date':valid_date(r['on_sale_date']) if not r['on_sale_uncertain'] else None,'source_url':'https://www.comics.org/issue/'+str(r['id'])+'/'}
        aliases=number_aliases(pairs,catalog)
        release=value.get('release_issue') or {}
        num=cv.number(release.get('number'));num=aliases.get(num,num)
        if num:
            # Confirm the observed listing, even when the dated snapshot lacks that issue.
            date=datetime.datetime.fromtimestamp(release['listed'],datetime.timezone.utc).date().isoformat()
            if num not in catalog:catalog[num]={'number':num,'title':'','date':date,'store_date':date,'source_url':None,'release_year':release['year']}
            else:
                catalog[num]['release_year']=release['year']
                if not catalog[num].get('store_date') and not catalog[num].get('date'):catalog[num].update(date=date,store_date=date)
        for i in recent or []:
            num,legacy=issue_numbers(i.get('issue_number'))
            if not num or num in catalog:continue
            pairs.append((num,legacy))
            catalog[num]={'number':num,'title':i.get('name') or '', 'date':valid_date(i.get('cover_date')),'store_date':valid_date(i.get('store_date')),'source_url':'https://www.comics.org/issue/'+str(i['id'])+'/'}
        aliases=number_aliases(pairs,catalog)
        have=set();unknown=0
        for row in rows:
            ident=cv.identity(row,{})
            n=aliases.get(ident[3],ident[3]) if ident else None
            if n in catalog:have.add(n)
            else:unknown+=1
        missing=sorted((i for num,i in catalog.items() if num not in have),key=lambda i:float(i['number']))
        return {'state':'matched','provider':SOURCE,'snapshot':SNAPSHOT,'volume':v['name'],'year':v['year'],'catalog_total':len(catalog),'owned':len(have),'owned_numbers':sorted(have,key=float),'unknown_local':unknown,'unknown_catalog':int(v['current'] or bool(release)),'number_aliases':aliases,'missing':missing,'expires':int(time.time())+86400}
