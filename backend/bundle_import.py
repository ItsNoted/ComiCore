"""Import user-supplied ZIP bundles into existing, unambiguous library series.
Never retrieve external archives or extract paths supplied by the archive.
"""
import pathlib, re, shutil, stat, tempfile, threading, zipfile, os, collections
import comicvine
import gcd_local, sqlite3
MAX_UPLOAD=2*1024**3
MAX_UNCOMPRESSED=4*1024**3
MAX_MEMBER=1024**3
MAX_MEMBERS=1000
LOCK=threading.Lock()
EXT={'.cbz','.cbr','.cb7','.cbt','.pdf'}
class Busy(Exception):pass

def title_key(s):return comicvine.norm(comicvine.clean_series(re.sub(r'\s*\(of\s+\d{1,4}\)\s*$','',str(s or ''),flags=re.I).replace('&',' and '))[0])
def bundle_keys(preferred):
    keys={title_key(preferred.get(k)) for k in ('title','canonical_title','series') if preferred.get(k)}
    for k in ('title','canonical_title','series'):
        t=preferred.get(k) or ''
        if not t:continue
        keys.add(title_key(re.sub(r'^the\s+','',t,flags=re.I)))
        # A subtitle can be rendered as "The X" or "In the X" after a
        # delimiter. Keep the complete base and remaining words exact.
        keys.add(title_key(re.sub(r'([-–—:]\s*)the\s+',r'\1In the ',t,flags=re.I)))
        keys.add(title_key(re.sub(r'([-–—:]\s*)in the\s+',r'\1The ',t,flags=re.I)))
    for k in ('title','canonical_title','series'):
        t=preferred.get(k) or ''
        if re.search(r'\b(?:versus|vs\.?)\b',t,re.I):
            keys.add(title_key(re.sub(r'\bversus\b','vs',t,flags=re.I)))
            keys.add(title_key(re.sub(r'\bvs\.?\s+','versus ',t,flags=re.I)))
    # A possessive apostrophe can disappear from a source title. Add it
    # only when a unique exact local catalog title, publisher, year and
    # advertised numbered subset independently establish that spelling.
    if not preferred.get('source_only') and preferred.get('publisher') and preferred.get('year'):
        variants=set()
        for t in (preferred.get('title'),preferred.get('canonical_title')):
            if not t:continue
            base=comicvine.clean_series(t)[0]
            for m in re.finditer(r"\b[A-Za-z]{2,}\b",base):
                variants.add(title_key(base[:m.end()]+"'s"+base[m.end():]))
        if variants:
            try:
                with gcd_local.conn() as c:
                    wanted=set(preferred.get('numbers',[]));matches=[]
                    for v in c.execute('SELECT id,name FROM series WHERE normalized IN ('+','.join('?' for _ in variants)+') AND publisher_key=? AND year=? AND year_uncertain=0',(*sorted(variants),gcd_local.publisher(preferred['publisher']),preferred['year'])):
                        if not re.search(r"['’]s\b",v['name'],re.I) or title_key(re.sub(r"['’]s\b",'',v['name'],flags=re.I)) not in keys:continue
                        nums={n for _,n,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v['id'],)).fetchall())}
                        if wanted and wanted<=nums:matches.append(v['name'])
                    if len(matches)==1:keys.add(title_key(matches[0]))
            except (sqlite3.Error,OSError,TypeError,ValueError):pass
    if (preferred.get('source_only') and preferred.get('source_verified') and preferred.get('year')==1991
        and comicvine.publisher(preferred.get('publisher'))=='valiant' and title_key(preferred.get('title'))=='wwfbattlemania'
        and set(preferred.get('numbers',[]))=={'1','2','3','4','5'}):
        try:
            with gcd_local.conn() as c:
                v=c.execute("SELECT id FROM series WHERE id=25419 AND normalized='worldwrestlingfederationbattlemania' AND year=1991 AND issue_count=5 AND publisher='Acclaim / Valiant'").fetchone()
                if v:keys.add('worldwrestlingfederationbattlemania')
        except (sqlite3.Error,OSError):pass
    # Catalog-confirmed shorthand aliases. Scope to the exact publisher,
    # title and start year; arbitrary title prefixes are not aliases.
    aliases={
        ('dccomics',2011,'brightestdayaftermaththesearchforswampthing'):'Brightest Day Aftermath - The Search',
        ('bongo',2000,'bongocomicspresentsradioactiveman'):'Radioactive Man',
        ('darkhorsecomics',1995,'grendeltalesthedevilmaycare'):'Grendel Tales Devil May Care',
        ('darkhorsecomics',1993,'thedirtypairsimhell'):'Sim Hell',
        ('zenescopeentertainment',2016,'redagent'):'Grimm Fairy Tales Presents Red Agent',
        ('image',2010,'marineman'):"Ian Churchill's Marineman",
    }
    if (not preferred.get('source_only') and preferred.get('year')==1985
        and comicvine.publisher(preferred.get('publisher'))=='charlton' and title_key(preferred.get('canonical_title'))=='professorcoffin'
        and set(preferred.get('numbers',[]))=={'19','20','21'} and set((preferred.get('issue_segments') or {}).values())=={'gcd:11482'}):
        keys.add(title_key('Prof Coffin'))
    keys.update(scoped_run_aliases(preferred))
    alias=aliases.get((comicvine.publisher(preferred.get('publisher')),preferred.get('year'),title_key(preferred.get('canonical_title'))))
    if alias and not preferred.get('source_only'):
        nums=preferred.get('numbers') or []
        complete=bool(nums and len(set((preferred.get('issue_segments') or {}).values()))==1 and all((preferred.get('issue_totals') or {}).get(n)==len(nums) for n in nums))
        if complete or comicvine.publisher(preferred.get('publisher')) in ('dccomics','bongo'):keys.add(title_key(alias))
    return keys

def scoped_run_aliases(preferred):
    # Verified complete volumes whose scans use an established short title.
    # Do not generalize to arbitrary prefixes, other years or partial runs.
    scoped_aliases={
        ('dccomics',2003,'doctorfate','gcd:12448'):'Dr Fate',
        ('acclaimvaliant',1990,'captainnthegamemaster','gcd:22004'):'Captain N',
    }
    numbers=set(preferred.get('numbers') or [])
    segments=set((preferred.get('issue_segments') or {}).values())
    if (not preferred.get('source_only') and numbers=={'1','2','3','4','5'} and len(segments)==1
        and all((preferred.get('issue_totals') or {}).get(n)==5 for n in numbers)):
        short=scoped_aliases.get((gcd_local.publisher(preferred.get('publisher')),preferred.get('year'),title_key(preferred.get('canonical_title')),next(iter(segments))))
        if short:return {title_key(short)}
    return set()

def same_scan_publisher(label,publisher):
    a,b=comicvine.publisher(label),comicvine.publisher(publisher)
    return a==b or (a,b) in {('goldkey','western'),('whitman','western'),('oni','onipress'),('ace','acemagazines1940s1950s'),('acemagazines','acemagazines1940s1950s'),('quality','qualitycomics'),('qualty','qualitycomics'),('paradox','dccomics'),('redcircle','archiecomics'),('redcirclecomics','archiecomics')}

def catalog_issue_year(preferred,n,year):
    # A source pack can contain an extra unreleased issue, while its
    # published members have a unique local catalog identity.
    try:
        with gcd_local.conn() as c:
            v=c.execute('SELECT id FROM series WHERE normalized=? AND publisher_key=? AND year=? AND year_uncertain=0',
                (comicvine.norm(comicvine.clean_series(preferred['title'])[0]),gcd_local.publisher(preferred['publisher']),preferred['year'])).fetchall()
            if len(v)!=1:return False
            rows=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(v[0]['id'],)).fetchall()
            matches=[r for r,num,_ in gcd_local.catalog_number_rows(rows) if num==n]
            return len(matches)==1 and year in {str(matches[0][k] or '')[:4] for k in ('key_date','on_sale_date')}
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):return False

def member_context(member_path,preferred,require_dates=False):
    if not member_path or not preferred or preferred.get('source_only'):return False
    # Number-only names need independent exact full series/range evidence
    # in their parent directory, scoped to a complete known volume.
    parent=pathlib.PurePosixPath(member_path).parent.name
    parent=re.sub(r'(?:\s+\((?:(?i:digital|scan)(?:-[A-Za-z ._]{1,40})?|[A-Za-z][A-Za-z ._]{0,40}-[A-Za-z][A-Za-z ._]{0,40})\)|\s+(?i:c2c|ctc))+$','',parent)
    vintage=re.fullmatch(r'(.+?)\s*\(([^()]{1,70})\)\s*\(((?:18|19|20)\d{2})\)\s*\(c\)\s+#?0*(\d+)\s*[-–—]\s*0*(\d+)',parent,re.I)
    if vintage:
        t=re.sub(r'^(.+?),\s*(The|A|An)$',r'\2 \1',vintage[1],flags=re.I)
        if not same_scan_publisher(vintage[2],preferred['publisher']):return False
        parent=f'{t} {vintage[4]}-{vintage[5]} ({vintage[3]})'
    m=re.fullmatch(r'(.+?)\s+#?0*(\d+)\s*[-–—]\s*0*(\d+)(?:\s*\(((?:18|19|20)\d{2})(?:[-–]((?:18|19|20)\d{2}))?\))?',parent)
    if m:
        tagged=re.fullmatch(r'(.+?)\s*\(([^()]{1,70})\)',m[1])
        if tagged and same_scan_publisher(tagged[2],preferred['publisher']):
            parent=tagged[1]+parent[len(m[1]):]
            m=re.fullmatch(r'(.+?)\s+#?0*(\d+)\s*[-–—]\s*0*(\d+)(?:\s*\(((?:18|19|20)\d{2})(?:[-–]((?:18|19|20)\d{2}))?\))?',parent)

    if not m:
        extra=re.fullmatch(r'(.+?)\s+#?0*(\d+)\s*[-–—]\s*0*(\d+)\s*\+\s*0*(\d+)\s*\(((?:18|19|20)\d{2})\)',parent)
        nums=set(preferred.get('numbers',[]))
        if extra and int(extra[3])-int(extra[2]) in range(1000):
            return (title_key(extra[1]) in bundle_keys(preferred) and int(extra[5])==preferred['year']
                and nums==({str(n) for n in range(int(extra[2]),int(extra[3])+1)}|{str(int(extra[4]))})
                and len(set((preferred.get('issue_segments') or {}).values()))==1
                and all((preferred.get('issue_totals') or {}).get(n)==len(nums) for n in nums))
    if not m or (require_dates and not m[4]):return False
    if m[4] and (int(m[4])!=preferred['year'] or (m[5] and not preferred['year']<=int(m[5])<=preferred['end_year'])):return False
    nums=set(preferred.get('numbers',[]))
    if not nums or len(nums)>1000 or int(m[3])<int(m[2]) or int(m[3])-int(m[2])>1000:return False
    return (title_key(m[1]) in bundle_keys(preferred) and nums=={str(n) for n in range(int(m[2]),int(m[3])+1)}
        and len(set((preferred.get('issue_segments') or {}).values()))==1
        and all((preferred.get('issue_totals') or {}).get(n)==len(nums) for n in nums))

def normalize_complete_run_scan(stem,preferred,member_path):
    """Recognize bounded legacy scanner labels only inside an exact full catalog run."""
    if not member_context(member_path,preferred,require_dates=True):return stem
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)(.+)',stem,re.I)
    if not m or title_key(m[1]) not in bundle_keys(preferred):return stem
    n=comicvine.number(m[2]);suffix=m[3].strip()
    if n not in preferred['numbers'] or not (preferred.get('issue_segments') or {}).get(n):return stem
    route=(preferred.get('issue_targets') or {}).get(n) or preferred
    options=(preferred.get('issue_year_options') or {}).get(n) or []
    actual=(preferred.get('issue_years') or {}).get(n)
    date=None;label=None
    # Bracketed publisher (with optional year) and a separate c2c scan marker.
    tagged=re.fullmatch(r'(?:(?:ctc|c2c)\s+)?\[([A-Za-z][A-Za-z .&-]{0,60}?)(?:\s+((?:18|19|20)\d{2}))?\](?:\s*\([^()]{1,100}\))*(?:\s+(?:ctc|c2c))?',suffix,re.I)
    if tagged:
        label,date=tagged[1],tagged[2]
    # Bare publisher + explicit month/year, independently checked against catalog.
    month=re.fullmatch(r'([A-Za-z][A-Za-z .&-]{0,60}?)\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+((?:18|19|20)\d{2})\s+(?:ctc|c2c)',suffix,re.I)
    if month:label,date=month[1],month[2]
    # A bare cover-to-cover marker and scanner handle are not date evidence;
    # only a known canonical year in the exact full catalog can supply it.
    c2c=re.fullmatch(r'(?:ctc|c2c)(?:\s*\([^()]{1,100}\))*',suffix,re.I)
    # Exact numbered story subtitle with combined publisher/year, or a
    # hyphen-delimited subtitle around an explicit year. No numeric ranges,
    # added year, collection marker or empty story may be stripped.
    story=r'[A-Za-zÀ-ÿ][^0-9()\[\]#\r\n]{0,119}'
    imprint=re.fullmatch(r'\s*[-–—:]\s*('+story+r')\s*\(([A-Za-z][A-Za-z .&-]{0,60}?)\s+((?:18|19|20)\d{2})\)(?:\s*\([^()]{1,100}\))*',suffix,re.I)
    before=re.fullmatch(r'\s*[-–—:]\s*('+story+r')\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^()]{1,100}\))*',suffix,re.I)
    after=re.fullmatch(r'\(((?:18|19|20)\d{2})\)\s*[-–—:]\s*(?:\[[A-Za-z][A-Za-z .&-]{0,50}\]\s*)?('+story+r')',suffix,re.I)
    if imprint:label,date=imprint[2],imprint[3]
    elif before:date=before[2]
    elif after:date=after[1]
    if not (tagged or month or c2c or imprint or before or after):return stem
    if label and not same_scan_publisher(label,route['publisher']):return stem
    if date is None:date=actual or (options[0] if len(options)==1 else None)
    if not date or date not in options:return stem
    # Reject any independent contradictory year embedded in the remaining tags.
    years=re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)',suffix)
    if any(y!=date for y in years):return stem
    return f'{m[1]} {n} ({date})'

def vintage_scan_stem(stem,preferred,member_path):
    """Normalize legacy full-run scans with independently verified catalog numbers.
    Require the exact dated complete parent, and never ignore contradictory years."""
    if not member_context(member_path,preferred,require_dates=True):return stem
    keys=bundle_keys(preferred)
    # Scanner database reference before the exact title is not the issue;
    # require an explicit matching publisher tag and exact date/issue.
    prefixed=re.fullmatch(r'\d{5,9}\s+(.+?)\s+#?0*(\d+)\s*\(((?:18|19|20)\d{2})\)\s+(?:c2c|ctc)\s*\(([^()]+)\)',stem,re.I)
    if prefixed and title_key(prefixed[1]) in keys:
        n=comicvine.number(prefixed[2]);y=prefixed[3]
        if n in preferred['numbers'] and y in ((preferred.get('issue_year_options') or {}).get(n) or []) and same_scan_publisher(prefixed[4],preferred['publisher']):return f'{prefixed[1]} {n} ({y})'
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)(?:\s+(.+))',stem,re.I)
    if not m or title_key(m[1]) not in keys:return stem
    n=comicvine.number(m[2]);suffix=m[3].strip()
    if n not in preferred['numbers']:return stem
    options=(preferred.get('issue_year_options') or {}).get(n) or []
    actual=(preferred.get('issue_years') or {}).get(n)
    # Exact scan-publisher aliases are scoped to the catalog publisher;
    # only known vintage scan credits or bounded technical flags are ignored.
    publabels={'acemagazines1940s1950s':r'Ace(?:\s+Magazines)?','qualitycomics':r'Qual(?:i)?ty(?:\s+Comics)?'}
    pub=publabels.get(comicvine.publisher(preferred['publisher']))
    pg=r'[1-9]\d{0,3}p(?:g)?'
    month=r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    credit=r'(?:Titansfan|RH|DaveH|JVJ|Geo|Rangerhouse|Soothsayr|Krac(?:alactaka)?|ABPC|K|a nonny moose|Cimmerian32|NMS)'
    credits=rf'(?:[\s,.\-+&()]*{credit})*[\s,.\-+&()]*'
    year=r'((?:18|19|20)\d{2})'
    # A plain parenthesized date and bounded page count, or an exact note
    # that an ad page is missing. Both are scan annotations, not editions.
    m1=re.fullmatch(rf'\({year}\)\s+(?:{pg}|-\s*no\s+ad(?:d)?s,\s*NMS)',suffix,re.I)
    dated=None
    if m1:dated=m1[1]
    if pub and not dated:
        # Publisher before/after date, month, page count and known credit.
        # Accept only these explicit patterns; unknown suffixes remain held.
        patterns=[
          rf'{pub}\s+{year}',
          rf'\({pub}\s+{year}\)(?:\s*\((?:c2c|ctc|from the JVJ collection)\))*',
          rf'{year}',
          rf'{year}\s+{pg}(?:\s+{pub})?{credits}',
          rf'{year}\s+(?:0[1-9]|1[0-2])\.{pub}\s+(?:c2c|ctc)\.{credit}',
          rf'\({year}\)\s+{pg}(?:\s+{pub})?{credits}',
          rf'(?:c2c\s+)?(?:Cvr Upgrade\s+)?{pub}\s+{month}\s+{year}{credits}',
          rf'(?:c2c\s+)?{pub}\s+{year}\s+{month}{credits}',
        ]
        for pat in patterns:
            match=re.fullmatch(pat,suffix,re.I)
            if match:dated=match[1];break
        if not dated:
            # Credits/publisher only. Exact complete-volume parent, exact
            # number, independently known canonical catalog year required.
            undated=re.fullmatch(rf'(?:{pub}\s+)?{credit}(?:[\s.\-]+{credit})*|\[{pub}\]|{pub}\s+(?:c2c|ctc)',suffix,re.I)
            if undated:dated=actual or (options[0] if len(options)==1 else None)
    if not dated or dated not in options:return stem
    return f'{m[1]} {n} ({dated})'

def catalog_scan_label(stem,preferred,member_path):
    """Interpret bounded technical labels only in an exact complete catalog run.
    Cross-year scan dates require an independently cataloged cover or on-sale date."""
    if not member_context(member_path,preferred,require_dates=True):return stem
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*((?:\[|\(|c2c\b|ctc\b).+)',stem,re.I)
    if not m or title_key(m[1]) not in bundle_keys(preferred):return stem
    n=comicvine.number(m[2]);tail=m[3]
    if n not in preferred['numbers']:return stem
    route=(preferred.get('issue_targets') or {}).get(n) or preferred
    y=label=None
    match=re.fullmatch(r'\[((?:18|19|20)\d{2})-(?:0[1-9]|1[0-2])\]',tail)
    if match:y=match[1]
    scan=re.fullmatch(r'\(((?:18|19|20)\d{2})\)\s+(?:c2c|ctc)\s+\(([^()]{1,60})\)\s+\d{5,9}',tail,re.I)
    if scan:y,label=scan[1],scan[2]
    pages=re.fullmatch(r'\(((?:18|19|20)\d{2})\)\s+[1-9]\d{0,3}p(?:g)?\s+\[([A-Za-z .&-]{1,60})\]',tail,re.I)
    if pages:y,label=pages[1],pages[2]
    month=re.fullmatch(r'\(((?:18|19|20)\d{2})-(?:0[1-9]|1[0-2])-([A-Za-z .&-]{1,60})\)\s+[1-9]\d{0,3}p(?:g)?\s*\((?:GETFREE-DREGS|benedict)\)(?:\s*\[([A-Za-z .&-]{1,60})\])?',tail,re.I)
    if month:
        y,label=month[1],month[2]
        if month[3] and not same_scan_publisher(month[3],route['publisher']):return stem
    vintage=re.fullmatch(r'(?:c2c|ctc)\s+([A-Za-z .&-]{1,60})\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+((?:18|19|20)\d{2})\s+titanfan',tail,re.I)
    if vintage:label,y=vintage[1],vintage[2]
    if not y or label and not same_scan_publisher(label,route['publisher']):return stem
    opts=(preferred.get('issue_year_options') or {}).get(n) or []
    if y not in opts:
        # Plans omit dates before the cover-year start. Check the exact
        # on-sale date of this specific locally cataloged issue.
        if not label or int(y)!=preferred['year']-1 or not catalog_issue_year(preferred,n,y):return stem
        actual=(preferred.get('issue_years') or {}).get(n)
        y=actual or (opts[0] if len(opts)==1 else None)
        if not y or y not in opts:return stem
    return f'{m[1]} {n} ({y})'

def verified_alternate_edition(meta,publisher,series,num,year):
    # The creator's official Alpha Eve release list identifies Frame Trap
    # as issue 4: https://globalcomix.com/c/freakier-than-normal .
    # The Antarctic Press print issue is GCD 2650583 (2024-08-07).
    # Match only this exact original digital issue; never treat unrelated
    # alternate publishers/year labels as interchangeable.
    if (comicvine.publisher(publisher)!='antarcticpress' or title_key(series)!='freakierthannormal'
        or not str(series).endswith('(2024)') or num!='4' or year!='2024'
        or comicvine.publisher(meta.get('publisher'))!='alphaeve'
        or title_key(meta.get('series'))!='freakierthannormalframetrap'
        or str(meta.get('year') or '')!='2023' or str(meta.get('month') or '')!='2'
        or (meta.get('issue_number') and comicvine.number(meta.get('issue_number'))!='4')
        or meta.get('volume')):return False
    try:
        with gcd_local.conn() as c:
            r=c.execute('SELECT s.name,s.publisher,s.year,i.number,i.key_date,i.on_sale_date FROM series s JOIN issue i ON i.series_id=s.id WHERE s.id=213953 AND i.id=2650583').fetchall()
        return len(r)==1 and title_key(r[0]['name'])=='freakierthannormal' and comicvine.publisher(r[0]['publisher'])=='antarcticpress' and r[0]['year']==2024 and comicvine.number(r[0]['number'])=='4' and '2024-08-07' in (r[0]['key_date'],r[0]['on_sale_date'])
    except (sqlite3.Error,OSError,ValueError,TypeError):return False

def verified_joint_publisher(meta,publisher,series,num,year):
    """Validate a limited run with one embedded co-publisher and exact part evidence."""
    parts={comicvine.publisher(p.strip()) for p in str(publisher).split(';')}
    title,start=comicvine.clean_series(series)
    if (len(parts)<2 or comicvine.publisher(meta.get('publisher')) not in parts or
        title_key(meta.get('series'))!=title_key(title) or comicvine.number(meta.get('issue_number'))!=num or
        not start or not num or not num.isdigit() or not year.isdigit()):return False
    part=re.fullmatch(r'Part\s+(\d+)\s+of\s+(\d+)',str(meta.get('issue_title') or ''),re.I)
    if not part or comicvine.number(part[1])!=num:return False
    try:
        with gcd_local.conn() as c:
            volumes=c.execute('SELECT id,publisher,issue_count FROM series WHERE normalized=? AND year=? AND year_uncertain=0 AND current=0',(title_key(title),start)).fetchall()
            volumes=[v for v in volumes if {comicvine.publisher(p.strip()) for p in v['publisher'].split(';')}==parts and v['issue_count']==int(part[2])]
            if len(volumes)!=1:return False
            rows=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(volumes[0]['id'],)).fetchall()
            if {n for _,n,_ in gcd_local.catalog_number_rows(rows)}!={str(i) for i in range(1,int(part[2])+1)}:return False
            matches=[r for r,n,_ in gcd_local.catalog_number_rows(rows) if n==num]
            if len(matches)!=1:return False
            q=matches[0];dates={str(q[k] or '')[:4] for k in ('key_date','on_sale_date')}
            if year not in dates:return False
            embedded=str(meta.get('year') or '')
            if embedded==year:return True
            # Only issue one of a dated complete run may have a previous-year
            # scan typo, with matching catalog cover month and release year.
            return (num=='1' and year==str(start) and embedded==str(start-1)
                and str(q['key_date'] or '').startswith(year+'-')
                and str(meta.get('month') or '').zfill(2)==str(q['key_date'])[5:7]
                and str(q['on_sale_date'] or '')[:4]==year)
    except (sqlite3.Error,OSError,ValueError,TypeError):return False

def verified_original_publisher(meta,publisher,series,num,year):
    """Exact catalog-confirmed original publisher despite mislabeled digital ComicInfo.
    Scope this exception to the title/volume whose printed covers and catalog agree."""
    if verified_alternate_edition(meta,publisher,series,num,year) or verified_joint_publisher(meta,publisher,series,num,year):return True
    if (comicvine.publisher(publisher)!='archangelstudios' or
        title_key(series)!='theredstarswordoflies' or not str(series).endswith('(2006)') or
        comicvine.publisher(meta.get('publisher')) not in {'marvel','crossgen'} or
        title_key(meta.get('series'))!='theredstarswordoflies' or str(meta.get('volume'))!='2006' or
        comicvine.number(meta.get('issue_number'))!=num or str(meta.get('year'))!=year or
        {'1':'2006','2':'2007','3':'2008'}.get(num)!=year):return False
    try:
        with gcd_local.conn() as c:
            rows=c.execute('SELECT id FROM series WHERE normalized=? AND publisher_key=? AND year=2006 AND year_uncertain=0 AND current=0 AND issue_count=3',('theredstarswordoflies','archangelstudios')).fetchall()
            if len(rows)!=1:return False
            issues=c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(rows[0]['id'],)).fetchall()
            return {n for _,n,_ in gcd_local.catalog_number_rows(issues)}=={'1','2','3'}
    except (sqlite3.Error,OSError,TypeError,ValueError):return False

def catalog_legacy_member(stem, preferred, member_path):
    """Exact full catalog run, independently matching archive parent and scan label."""
    if not preferred or preferred.get('source_only') or not member_path:return stem
    nums=set(preferred.get('numbers',[]));segments=preferred.get('issue_segments') or {}
    if not nums or nums!={str(i) for i in range(1,len(nums)+1)} or len({segments.get(n) for n in nums})!=1 or any((preferred.get('issue_totals') or {}).get(n)!=len(nums) for n in nums):return stem
    segment=next(iter({segments.get(n) for n in nums}))
    if not str(segment).startswith('gcd:'):return stem
    canonical=preferred.get('canonical_title') or preferred['title'];keys=bundle_keys(preferred)
    parent=pathlib.PurePosixPath(member_path).parent.name
    # A catalog-confirmed swapped crossover title: never generalize word order.
    if (comicvine.publisher(preferred['publisher'])=='darkhorsecomics' and preferred['year']==1996 and title_key(canonical)=='tarzanjohncarterwarlordsofmars' and segment=='gcd:5622'):
        m=re.fullmatch(r'John Carter - Tarzan Warlords of Mars \(0*(\d+) of 0*(\d+)\)',stem,re.I)
        if m and re.fullmatch(r'John Carter - Tarzan Warlords of Mars 0*1-0*4',parent,re.I) and int(m[2])==len(nums):
            n=comicvine.number(m[1]);actual=(preferred.get('issue_years') or {}).get(n)
            if n in nums and actual:return f'{canonical} {n} ({actual})'
    # Exact title, publisher and page-count annotation, tied to full parent range.
    m=re.fullmatch(r'(.+?)\s+0*(\d+)\s+([A-Za-z][A-Za-z .&-]{0,60})\s*\([1-9]\d{0,3}\s+pgs?\)',stem,re.I)
    q=re.fullmatch(r'(.+?)\s+0*(\d+)-0*(\d+)\s+([A-Za-z][A-Za-z .&-]{0,60})',parent,re.I)
    if m and q and title_key(m[1]) in keys and title_key(q[1]) in keys and int(q[2])==1 and int(q[3])==len(nums) and same_scan_publisher(m[3],preferred['publisher']) and same_scan_publisher(q[4],preferred['publisher']):
        n=comicvine.number(m[2]);actual=(preferred.get('issue_years') or {}).get(n)
        if n in nums and actual and actual in ((preferred.get('issue_year_options') or {}).get(n) or []):return f'{canonical} {n} ({actual})'
    # Historical Marvel imprints and explicitly numbered series runs.
    m=re.fullmatch(r'(.+?)\s*\((\d+)(?:st|nd|rd|th) series\)\s+0*(\d+)\s*\((Atlas|Timely)[ .]+((?:18|19|20)\d{2})\)((?:\s*\([^()]{1,100}\))*)',stem,re.I)
    q=re.fullmatch(r'(.+?)\s*\((\d+)(?:st|nd|rd|th) series\)\s+0*(\d+)-0*(\d+)\s*\((Atlas|Timely)[ .]+((?:18|19|20)\d{2})(?:-((?:18|19|20)\d{2}))?\)',parent,re.I)
    if m and q and comicvine.publisher(preferred['publisher'])=='marvel' and title_key(m[1]) in keys and title_key(q[1]) in keys and m[2]==q[2] and int(q[3])==1 and int(q[4])==len(nums) and m[4].casefold()==q[5].casefold() and int(q[6])==preferred['year'] and int(q[7] or q[6])==preferred['end_year']:
        n=comicvine.number(m[3]);y=m[5];imprint=m[4].casefold()
        if (imprint=='timely' and 1939<=int(y)<=1950 or imprint=='atlas' and 1951<=int(y)<=1957) and n in nums and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
            try:
                with gcd_local.conn() as c:
                    rows=c.execute('SELECT id,year FROM series WHERE normalized=? AND publisher_key=? AND year_uncertain=0 ORDER BY year,id',(comicvine.norm(canonical),'marvel')).fetchall()
                ordinal=int(m[2])-1
                if 0<=ordinal<len(rows) and 'gcd:'+str(rows[ordinal]['id'])==segment and rows[ordinal]['year']==preferred['year']:return f'{canonical} {n} ({y})'
            except (OSError,ValueError,sqlite3.Error,TypeError):pass
    return stem

def catalog_volume_start_label(meta,name,preferred,keys):
    """Correct a series-start-year tag only with exact cached CV identity.
    The embedded numeric volume, issue, publisher, series, and story title
    (or exact numbered story arc) must independently agree with the catalog.
    No correction for source-only, missing/ambiguous dates, or dated XML.
    """
    if not preferred or preferred.get('source_only') or not preferred.get('catalog_number_verified'):return None
    n=comicvine.number(meta.get('issue_number'));old=str(meta.get('year') or '')
    if not n or n not in preferred['numbers'] or meta.get('month') or meta.get('day') or not old.isdigit():return None
    volume=(preferred.get('issue_segments') or {}).get(n)
    if not isinstance(volume,int) or str(meta.get('volume') or '')!=str(volume):return None
    canonical=(preferred.get('issue_years') or {}).get(n);opts=(preferred.get('issue_year_options') or {}).get(n)
    if not canonical or opts!=[canonical] or not preferred['year']<=int(canonical)<=preferred['end_year'] or int(old)>=int(canonical):return None
    route=(preferred.get('issue_targets') or {}).get(n) or preferred
    if comicvine.clean_series(route['series'])[1]!=int(old) or not meta.get('publisher') or comicvine.publisher(meta['publisher'])!=comicvine.publisher(route['publisher']) or not meta.get('series') or title_key(meta['series']) not in keys:return None
    fn=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*(?:\(of\s+\d+\)\s*)?\(((?:18|19|20)\d{2})\)((?:\s*\([^()]*\))*)',pathlib.PurePosixPath(name).stem,re.I)
    if not fn or title_key(fn[1]) not in keys or comicvine.number(fn[2])!=n or fn[3]!=old:return None
    if any(y!=old for y in re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)',fn[4])):return None
    try:
        entries=comicvine.cache_get('series-issues',str(volume)) or []
        matches=[i for i in entries if (i.get('volume') or {}).get('id')==volume and comicvine.number(i.get('issue_number'))==n]
        if len(matches)!=1:return None
        i=matches[0]
        if title_key((i.get('volume') or {}).get('name')) not in keys:return None
        dates={d[:4] for k in ('store_date','cover_date') if (d:=gcd_local.valid_date(i.get(k)))}
        if dates!={canonical}:return None
        a=str(meta.get('issue_title') or '').strip();b=str(i.get('name') or '').strip()
        if not a or not b:return None
        # Providers may use a different subtitle for the same exact
        # numbered story arc; a shared broad series name is insufficient.
        if comicvine.norm(a)!=comicvine.norm(b):
            pat=r'(.+?)\s*,?\s+Part\s+(\d+)\s*:\s*\S'
            aa=re.match(pat,a,re.I);bb=re.match(pat,b,re.I)
            if not aa or not bb or comicvine.norm(aa[1])!=comicvine.norm(bb[1]) or aa[2]!=bb[2]:return None
        return {'publisher':route['publisher'],'series':route['series'],'number':n,'year':canonical,'verified_bundle_titles':sorted(keys),**({'source_verified':True,'source_page':preferred['source_page']} if preferred.get('source_verified') else {})}
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error):return None

def catalog_vintage_filename(stem,preferred,member_path,keys):
    """Normalize bounded scan/date labels, not issue identity or unrelated editions."""
    # Exact, dated catalog and complete matching parent range; permit a
    # date-free parent only when the member supplies a cataloged date.
    parent_ok=member_context(member_path,preferred)
    dated_parent=member_context(member_path,preferred,require_dates=True)
    # Explicit Vol. qualifier in the parent is independently checked
    # against the listing, never removed from an unrelated volume.
    if not parent_ok and member_path:
        parent=pathlib.PurePosixPath(member_path).parent.name
        v=re.fullmatch(r'(.+?)\s+Vol\.?\s+(\d+)\s+(\d+\s*[-–—]\s*\d+\s*\([^()]+\))',parent,re.I)
        adv=re.search(r'\s+Vol\.?\s+(\d+)$',preferred.get('title',''),re.I)
        if v and adv and v[2]==adv[1] and title_key(v[1]) in keys:
            parent_ok=dated_parent=member_context(v[1]+' '+v[3]+'/file.cbz',preferred,require_dates=True)
    if preferred.get('source_only') or not parent_ok:return stem
    month=r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    year=r'((?:18|19|20)\d{2})'
    # "Title - YEAR - #NN" legacy scan filenames.
    reverse=re.fullmatch(rf'(.+?)\s+-\s+{year}\s+-\s+0*(\d+)',stem)
    if reverse:
        n=comicvine.number(reverse[3]);y=reverse[2]
        if title_key(reverse[1]) in keys and n in preferred['numbers'] and str((preferred.get('issue_segments') or {}).get(n,'')).startswith('gcd:') and y in (preferred.get('issue_year_options') or {}).get(n,[]):return f'{reverse[1]} {n} ({y})'
        return stem
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*(.+)',stem,re.I)
    if not m or title_key(m[1]) not in keys:return stem
    n=comicvine.number(m[2]);tail=m[3].strip()
    if n not in preferred['numbers'] or not str((preferred.get('issue_segments') or {}).get(n,'')).startswith('gcd:'):return stem
    route=(preferred.get('issue_targets') or {}).get(n) or preferred
    opts=(preferred.get('issue_year_options') or {}).get(n,[])
    y=label=None
    # Month/year plus a recognized scanner credit.
    v=re.fullmatch(rf'\({month}\s+{year}\)\s*\[Pyramid\]',tail,re.I)
    if v:y=v[1]
    # Exact publisher and month/year with known cover-to-cover credits.
    v=re.fullmatch(rf'\({month}\s+{year}-([A-Za-z .&-]+)\)\s+c2c\s*\([^()]+\)',tail,re.I)
    if v:y,label=v[1],v[2]
    v=re.fullmatch(rf'\(c2c\)\s*\({year}-(?:0[1-9]|1[0-2])\)\s*\(([A-Za-z .&-]+)\)\s+Krac Comicwanderer',tail,re.I)
    if v:y,label=v[1],v[2]
    v=re.fullmatch(rf'c2c\s+([A-Za-z .&-]+?)\s+{month}\s+{year}\s+Kracalactaka DMiles',tail,re.I)
    if v:label,y=v[1],v[2]
    v=re.fullmatch(rf'\(([A-Za-z .&-]+?)\s+{year}\)\s+c2c\s*\([^()]+\)',tail,re.I)
    if v:label,y=v[1],v[2]
    # Limited-run count, exact publisher and specific date.
    v=re.fullmatch(rf'\(of\s+(\d+)\)\s*\[([A-Za-z .&-]+)\]\s*\({month}\s+{year}\)\s*\([^()]+\)\s+c2c',tail,re.I)
    if v and int(v[1])==(preferred.get('issue_totals') or {}).get(n):label,y=v[2],v[3]
    v=re.fullmatch(rf'\({year}\)(?:\s*\([^()]+\))+\s+c2c',tail,re.I)
    if v:y=v[1]
    # An unclosed imprint tag is accepted only with exact dated parent,
    # known publisher, unique catalog year and no other filename text.
    v=re.fullmatch(r'\(([A-Za-z .&-]+)',tail)
    if v and dated_parent:
        actual=(preferred.get('issue_years') or {}).get(n)
        label,y=v[1],actual if actual in opts else (opts[0] if len(opts)==1 else None)
    if not y or y not in opts:return stem
    if label and not same_scan_publisher(label,route['publisher']):return stem
    if any(t!=y for t in re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)',tail)):return stem
    return f'{m[1]} {n} ({y})'

def multi_title_member(meta,name,preferred):
    stem=pathlib.PurePosixPath(name).stem
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)(?:\s+(.*))?',stem,re.I)
    if not m:return None
    n=comicvine.number(m[2]);route=(preferred.get('issue_targets') or {}).get(n);label=(preferred.get('issue_series_titles') or {}).get(n)
    if not route or not label or title_key(m[1])!=title_key(label):return None
    if meta.get('series') and title_key(meta['series'])!=title_key(label):return None
    if meta.get('issue_number') and comicvine.number(meta['issue_number'])!=n:return None
    if meta.get('publisher') and not same_scan_publisher(meta['publisher'],route['publisher']):return None
    opts=(preferred.get('issue_year_options') or {}).get(n,[])
    actual=(preferred.get('issue_years') or {}).get(n)
    if not actual or actual not in opts:return None
    tail=(m[3] or '').strip()
    month=r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    y=None
    if tail:
        d=re.fullmatch(r'\((?:0[1-9]|1[0-2])-((?:18|19|20)\d{2})\)|\(((?:18|19|20)\d{2})\)(?:\s*\(titansfan\))?',tail,re.I)
        c=re.fullmatch(rf'c2c\s+(?:Archie Comics\s+)?\(Red Circle\)\s*\(((?:18|19|20)\d{{2}})\s+{month}\)\s+titansfan',tail,re.I)
        if d:y=d[1] or d[2]
        elif c and same_scan_publisher('Red Circle',route['publisher']):y=c[1]
        else:return None
    if y and y not in opts or meta.get('year') and str(meta['year']) not in opts:return None
    return {'publisher':route['publisher'],'series':route['series'],'number':n,'year':actual,'verified_bundle_titles':[title_key(label)]}

def target_for(meta,name,series_rows,preferred=None,member_path=None):
    if preferred and preferred.get('multi_title'):return multi_title_member(meta,name,preferred)
    title=meta.get('series'); num=comicvine.number(meta.get('issue_number')); year=str(meta.get('year') or '');pub=meta.get('publisher');filename_year=None
    # The preflight has verified both the advertised and canonical title.
    # Compare exact aliases only, never arbitrary shared prefixes.
    keys=bundle_keys(preferred) if preferred else set()
    if preferred and scoped_run_aliases(preferred) and not member_context(member_path,preferred,require_dates=True):
        keys-=scoped_run_aliases(preferred)
    corrected=catalog_volume_start_label(meta,name,preferred,keys)
    if corrected:return corrected
    def same_title(a,b):
        ka,kb=title_key(a),title_key(b)
        return ka==kb or bool(preferred and ka in keys and kb in keys)
    source_catalog_late=False
    def total_agrees(n,total):
        if not total:return True
        total=int(total)
        if total in (len(preferred['numbers']),(preferred.get('issue_totals') or {}).get(n)):return True
        # A separately numbered issue zero does not count toward a printed
        # (of N) total. Require the complete 0..N catalog run and dated
        # archive parent identity, not just a plausible number.
        nums=set(preferred.get('numbers') or [])
        if (not preferred.get('source_only') and n in nums and 1<=total<=1000
            and nums=={str(i) for i in range(total+1)}
            and len(set((preferred.get('issue_segments') or {}).values()))==1
            and all((preferred.get('issue_totals') or {}).get(i)==len(nums) for i in nums)
            and (preferred.get('issue_year_options') or {}).get(n)
            and member_context(member_path,preferred,require_dates=True)):
            return True
        if preferred.get('source_only') and preferred.get('source_verified'):
            return max((int(x) for x in preferred['numbers'] if x.isdigit()),default=1)<=total<=9999
        # An ongoing limited series may advertise its intended total, not
        # the number of issues cataloged so far. Require complete independent
        # embedded identity and a known dated issue, never just the label.
        route=(preferred.get('issue_targets') or {}).get(n) or preferred
        known=(preferred.get('issue_totals') or {}).get(n)
        # Some cancelled limited runs have a printed one-issue-larger
        # planned total. A complete uniquely cataloged numbered run,
        # exact parent range and independent date/issue checks later in
        # target_for are required; never accept a partial/ambiguous pack.
        if (known and total==known+1 and n in preferred['numbers'] and
            (preferred.get('issue_year_options') or {}).get(n) and member_context(member_path,preferred)):
            return True
        return bool(known and known<total<=9999 and re.search(r'(?i)\(limited series\)',name)
            and n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n)
            and meta.get('series') and title_key(meta['series']) in keys and comicvine.number(meta.get('issue_number'))==n
            and pub and comicvine.publisher(pub)==comicvine.publisher(route['publisher'])
            and year in ((preferred.get('issue_year_options') or {}).get(n) or [])
            and str(meta.get('volume') or '')==str(preferred['year']))
    def embedded_identity(n):
        if not preferred or preferred.get('source_only') or not preferred.get('source_verified'):return False
        route=(preferred.get('issue_targets') or {}).get(n) or preferred
        return bool(n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and meta.get('series') and title_key(meta['series']) in keys and comicvine.number(meta.get('issue_number'))==n and meta.get('publisher') and comicvine.publisher(meta['publisher'])==comicvine.publisher(route['publisher']))
    def date_agrees(filename_title,filename_number,filename_year):
        nonlocal source_catalog_late
        if not year or year==filename_year:return True
        # The original archive sometimes carries an earlier incorrect year
        # while the exact independently cataloged co-published issue agrees
        # with the filename, full-run context, number, title and publisher.
        n=comicvine.number(filename_number);known=(preferred.get('issue_years') or {}).get(n) if preferred else None
        if (preferred and preferred.get('catalog_copublished') and embedded_identity(n)
            and title_key(filename_title) in keys and known==filename_year and filename_year==str(preferred['year'])
            and year==str(preferred['year']-1) and member_context(member_path,preferred,require_dates=True)
            and (not meta.get('volume') or str(meta['volume'])==str(preferred['year']))):
            return True
        # A source-only bundle can have the series start year on the
        # scan label and a later actual issue year. Verify independently
        # against the exact local catalog and complete embedded identity.
        n=comicvine.number(filename_number)
        vol=re.search(r'(?i)\bv(?:ol(?:ume)?\.?)?\s*0*(\d+)\s+0*\d+\s*\(',name)
        if (preferred and preferred.get('source_only') and preferred.get('source_verified')
            and title and title_key(title) in keys and title_key(filename_title) in keys and num==n
            and n in preferred['numbers'] and pub and comicvine.publisher(pub)==comicvine.publisher(preferred['publisher'])
            and filename_year==str(preferred['year']) and year==str(preferred['end_year']+1)
            and vol and vol[1]==str(meta.get('volume') or '') and catalog_issue_year(preferred,n,year)):
            source_catalog_late=True;return True
        n=comicvine.number(filename_number)
        # Some bundle names use the series/campaign start year for every
        # issue. If the catalog knows that exact issue but lacks its date,
        # accept a following-year embedded publication date, only when
        # the complete title, number and publisher agree independently.
        if embedded_identity(n) and title_key(filename_title) in keys and filename_year==str(preferred['year']) and year==str(preferred['end_year']+1) and not (preferred.get('issue_year_options') or {}).get(n):return True

        # A numbered source pack may span distinct catalog segments, with
        # the earlier date used as its pack label. Accept only when ComicInfo
        # independently agrees with the precise later catalog volume and
        # both the parent and filename carry the same explicit volume number.
        if (preferred and not preferred.get('source_only') and title and title_key(title) in keys and num==n and pub
            and title_key(filename_title) in keys and filename_year==str(preferred['year'])):
            seg=(preferred.get('issue_segments') or {}).get(n)
            route=(preferred.get('issue_targets') or {}).get(n) or {}
            parent=pathlib.PurePosixPath(member_path or '').parent.name
            pack=re.fullmatch(r'(.+?)\s+v(?:ol(?:ume)?\.?)?\s*0*(\d+)\s+0*(\d+)[-–—]0*(\d+)\s*\(((?:18|19|20)\d{2})\)',parent,re.I)
            vol=re.search(r'(?i)\bv(?:ol(?:ume)?\.?)?\s*0*(\d+)\s+0*\d+\s*\(of\s+\d+\)',name)
            if (pack and vol and title_key(pack[1]) in keys and pack[2]==vol[1]==str(meta.get('volume') or '')
                and pack[5]==filename_year and 0<=int(pack[4])-int(pack[3])<1000
                and set(preferred['numbers'])=={str(i) for i in range(int(pack[3]),int(pack[4])+1)}
                and len(set((preferred.get('issue_segments') or {}).values()))>1 and str(seg).startswith('gcd:')
                and year==(preferred.get('issue_years') or {}).get(n) and int(year)>int(filename_year)
                and route.get('series','').endswith('('+year+')') and same_scan_publisher(pub,route.get('publisher'))):
                try:
                    with gcd_local.conn() as c:
                        rows=c.execute('SELECT s.name,s.publisher,s.year,i.number,i.key_date FROM series s JOIN issue i ON i.series_id=s.id WHERE s.id=?',(int(seg[4:]),)).fetchall()
                        matches=[r for r,num,_ in gcd_local.catalog_number_rows(rows) if num==n and title_key(r['name']) in keys and same_scan_publisher(r['publisher'],route['publisher']) and str(r['year'])==year and str(r['key_date'])[:4]==year]
                        if len(matches)==1:return True
                except (OSError,sqlite3.Error,ValueError,TypeError):pass
        # A later digital-edition label can differ from publication year.
        # Require independent agreement of actual ComicInfo and the exact
        # provider-backed catalog issue, including publisher and volume.
        n=comicvine.number(filename_number)
        if not preferred or preferred.get('source_only') or not re.search(r'(?i)\(digital\)',name):return False
        if not title or not num or not pub or num!=n or not same_title(title,filename_title) or title_key(title) not in keys:return False
        if n not in preferred['numbers'] or year!=(preferred.get('issue_years') or {}).get(n):return False
        route=(preferred.get('issue_targets') or {}).get(n) or preferred
        if comicvine.publisher(pub)!=comicvine.publisher(route['publisher']):return False
        volume=str(meta.get('volume') or '')
        if re.fullmatch(r'(?:18|19|20)\d{2}',volume) and int(volume)!=preferred['year']:return False
        return bool(re.fullmatch(r'(?:18|19|20)\d{2}',year) and int(filename_year)>int(year))
    # Scanner annotations in braces and duplicate bracketed series
    # start years occur in older scans. Normalize only in a known pack;
    # never strip arbitrary title text or conflicting year evidence.
    filename_stem=pathlib.PurePosixPath(name).stem
    if preferred:
        # Numbered legacy scan with a bracketed year and scanner tag.
        # Only normalize within a dated, complete catalog run; leave
        # contradictory issue dates and unknown partial bundles untouched.
        bracketed=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*\[((?:18|19|20)\d{2})\](?:\s*\([A-Za-z0-9 ._-]{1,80}\))?',filename_stem,re.I)
        if bracketed and not preferred.get('source_only') and preferred.get('source_verified') and member_context(member_path,preferred,require_dates=True) and title_key(bracketed[1]) in keys:
            n=comicvine.number(bracketed[2]);opts=(preferred.get('issue_year_options') or {}).get(n) or []
            if (n in preferred['numbers'] and str((preferred.get('issue_segments') or {}).get(n,'')).startswith('gcd:')
                and preferred['year']<=int(bracketed[3])<=preferred['end_year'] and (not opts or bracketed[3] in opts)
                and (not title or same_title(title,bracketed[1])) and (not num or num==n) and (not year or year==bracketed[3])):
                filename_stem=f'{bracketed[1]} {n} ({bracketed[3]})'
        # Co-published limited runs: exact complete parent, numbered scan,
        # independent ComicInfo part label and unique local catalog edition.
        joint=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*\(((?:18|19|20)\d{2})\)',filename_stem,re.I)
        if joint and not preferred.get('source_only') and title_key(joint[1]) in keys and member_context(member_path,preferred,require_dates=True):
            n=comicvine.number(joint[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            actual=(preferred.get('issue_years') or {}).get(n)
            if (n in preferred['numbers'] and actual==joint[3] and actual in ((preferred.get('issue_year_options') or {}).get(n) or [])
                and str((preferred.get('issue_segments') or {}).get(n,'')).startswith('gcd:')
                and verified_joint_publisher(meta,route['publisher'],route['series'],n,actual)):
                return {'publisher':route['publisher'],'series':route['series'],'number':n,'year':actual,'verified_bundle_titles':sorted(keys)}
        # Match a catalog-confirmed alternate edition without altering the
        # file's embedded original publication metadata.
        digital=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*\(((?:18|19|20)\d{2})\)\s*\(digital\)(?:\s*\([^()]{1,80}\))?',filename_stem,re.I)
        if digital and not preferred.get('source_only') and title_key(digital[1]) in keys:
            n=comicvine.number(digital[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            actual=(preferred.get('issue_years') or {}).get(n)
            if (n in preferred['numbers'] and digital[3]==str(meta.get('year') or '') and
                actual in ((preferred.get('issue_year_options') or {}).get(n) or []) and
                str((preferred.get('issue_segments') or {}).get(n))=='gcd:213953' and
                member_context(member_path,preferred,require_dates=True) and
                verified_alternate_edition(meta,route['publisher'],route['series'],n,actual)):
                return {'publisher':route['publisher'],'series':route['series'],'number':n,'year':actual,'verified_bundle_titles':sorted(keys|{title_key(meta['series'])}),**({'source_verified':True,'source_page':preferred['source_page']} if preferred.get('source_verified') else {})}
        # Older scans sometimes print a volume START year separately and a
        # month/year label. Verify the month and issue against the exact GCD
        # segment before normalizing; do not discard conflicting metadata.
        monthly=re.fullmatch(r'(.+?)\s+V(?:ol(?:ume)?\.?)?\s*((?:18|19|20)\d{2})\s+(?:#|Issue\s+)?0*(\d+)\s*\(([A-Za-z]+),?\s+((?:18|19|20)\d{2})\)',filename_stem,re.I)
        if monthly and not preferred.get('source_only') and title_key(monthly[1]) in keys:
            n=comicvine.number(monthly[3]);route=(preferred.get('issue_targets') or {}).get(n) or preferred;seg=str((preferred.get('issue_segments') or {}).get(n,''));y=monthly[5]
            if n not in preferred['numbers'] or y not in ((preferred.get('issue_year_options') or {}).get(n) or []) or str(comicvine.clean_series(route['series'])[1])!=monthly[2]:return None
            try:
                import datetime
                month=datetime.datetime.strptime(monthly[4],'%B').month
                prefix=f'{y}-{month:02d}'
                if seg.startswith('gcd:'):
                    with gcd_local.conn() as c:
                        dated=[r for r,k,_ in gcd_local.catalog_number_rows(c.execute('SELECT number,key_date,on_sale_date FROM issue WHERE series_id=?',(int(seg[4:]),)).fetchall()) if k==n]
                    if len(dated)!=1 or not any(str(dated[0][k] or '').startswith(prefix) for k in ('key_date','on_sale_date')):return None
                elif seg.isdigit():
                    # Comic Vine catalog-backed scans need exact embedded
                    # identity as well as the independently cached month.
                    if (not member_context(member_path,preferred,require_dates=True) or not title or title_key(title) not in keys or num!=n
                        or not pub or not same_scan_publisher(pub,route['publisher']) or year!=y or str(meta.get('volume') or '')!=monthly[2]
                        or (meta.get('month') and int(meta['month'])!=month)):return None
                    dated=[i for i in comicvine.cache_get('series-issues',seg) or [] if str(i.get('volume',{}).get('id'))==seg and title_key(i.get('volume',{}).get('name')) in keys and comicvine.number(i.get('issue_number'))==n]
                    if len(dated)!=1 or not any(str(dated[0].get(k) or '').startswith(prefix) for k in ('cover_date','store_date')):return None
                else:return None
            except (ValueError,OSError,sqlite3.Error,TypeError,KeyError):return None
            filename_stem=f'{monthly[1]} {n} ({y})'
        # An explicitly printed volume number verified across an entire GCD run
        # can establish a first issue's real year even when its filename uses
        # the immediately preceding advertised start year. Require matching
        # publisher annotations, exact title/number and verified catalog date.
        oldlabel=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*\(((?:18|19|20)\d{2})-([^()]{1,60})\)\s*\d+p\s*\[([^\[\]]{1,60})\]',filename_stem,re.I)
        if oldlabel and preferred.get('verified_printed_volume') and not preferred.get('source_only') and title_key(oldlabel[1]) in keys:
            n=comicvine.number(oldlabel[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred;seg=str((preferred.get('issue_segments') or {}).get(n,''));actual=(preferred.get('issue_years') or {}).get(n);label=oldlabel[3]
            if (n!='1' or n not in preferred['numbers'] or not seg.startswith('gcd:') or not actual or label!=str(preferred['year']) or int(actual)!=int(label)+1 or actual!=str(comicvine.clean_series(route['series'])[1]) or actual not in ((preferred.get('issue_year_options') or {}).get(n) or []) or not same_scan_publisher(oldlabel[4],route['publisher']) or not same_scan_publisher(oldlabel[5],route['publisher'])):return None
            if (title and not same_title(title,oldlabel[1])) or (num and num!=n) or (pub and not same_scan_publisher(pub,route['publisher'])) or (year and year not in (label,actual)):return None
            filename_stem=f'{oldlabel[1]} {n} ({actual})';year=actual
        if not preferred.get('source_only') and member_context(member_path,preferred,require_dates=True):
            filename_stem=re.sub(r'(?i)(?<=\))\s*\[alt scan\](?=\s*(?:\(|$))','',filename_stem)
        # Publisher's individually listed graphic novel volumes, not generic
        # unnumbered issues. Exact publisher/book title/year proof only.
        # https://markosia.com/horror-the-occult/
        if (preferred.get('source_only') and preferred.get('source_verified') and comicvine.publisher(preferred.get('publisher'))=='markosiapublishing'
                and title_key(preferred.get('canonical_title'))=='alonenotlonely' and preferred.get('year')==2021 and preferred.get('end_year')==2025
                and set(preferred.get('numbers',[]))=={'1','2','3','4'}):
            editions={('alonenotlonely','2021'):'1',('alonenotlonely2leviathan','2022'):'2',('alonenotlonely3theoneironaut','2025'):'3',('alonenotlonely4dreamlogic','2025'):'4'}
            label=re.fullmatch(r'(.+?)\s*\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)',filename_stem,re.I)
            if label:
                edition=editions.get((title_key(label[1]),label[2]))
                if edition and not re.search(r'(?i)\b(?:tpb|omnibus|collected|preview|ashcan)\b',name):
                    filename_stem=f"{preferred['title']} #{edition} ({label[2]}){label[3]}"

        if preferred.get('source_only') and preferred.get('source_verified') and member_path:
            parent=pathlib.PurePosixPath(member_path).parent.name
            pack=re.fullmatch(r'(.+?)\s*\(T0*(\d+)-T0*(\d+)\)',parent,re.I)
            tome=re.fullmatch(r'(.+?)\s+T0*(\d+)\s*[-–—]\s*([A-Za-zÀ-ÿ][^0-9()\[\]#\r\n]{1,119})\s*\(((?:18|19|20)\d{2}|scanlation)\)',filename_stem,re.I)
            if pack and tome and title_key(pack[1]) in keys and title_key(tome[1]) in keys and 0<=int(pack[3])-int(pack[2])<1000:
                if set(preferred['numbers'])=={str(i) for i in range(int(pack[2]),int(pack[3])+1)} and comicvine.number(tome[2]) in preferred['numbers'] and (tome[4].casefold()=='scanlation' or preferred['year']<=int(tome[4])<=preferred['end_year']):
                    if tome[4].casefold()=='scanlation':
                        filename_stem=f'{tome[1]} {tome[2]}'
                    else:filename_stem=f'{tome[1]} {tome[2]} ({tome[4]})'
        if (not preferred.get('source_only') and member_context(member_path,preferred,require_dates=True)
            and comicvine.publisher(preferred.get('publisher'))=='europecomics' and preferred.get('year')==2017
            and title_key(preferred.get('canonical_title'))=='thebleibergproject'):
            # Publisher's exact volume titles and publication dates:
            # europecomics.com/album/1-ghosts-past/ and /album/2-deep-zone/
            m_album=re.fullmatch(r'(.+?)\s+0*(\d+)\s+([A-Za-z ]+?)(?:\s*\(((?:18|19|20)\d{2})\))?\s*\(Digital\)\s*\(Europe Comics\)',filename_stem,re.I)
            editions={'1':('ghostsofthepast','2017'),'2':('deepzone','2017')}
            if m_album and title_key(m_album[1]) in keys:
                n=comicvine.number(m_album[2]);e=editions.get(n)
                if e and n in preferred['numbers'] and title_key(m_album[3])==e[0] and (not m_album[4] or m_album[4]==e[1]) and e[1] in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    filename_stem=f'{m_album[1]} {n} ({e[1]})'
        if preferred.get('source_only') and 'worldwrestlingfederationbattlemania' in keys:
            w=re.fullmatch(r'World Wrestling Federation Battlemania\s+0*1\s*\(August 1991\)\s*\[Pyramid\]',filename_stem,re.I)
            if w and pathlib.PurePosixPath(member_path or '').parent.name=='WWF Battlemania 01-05':
                filename_stem='World Wrestling Federation Battlemania 1 (1991)'
        filename_stem=catalog_vintage_filename(filename_stem,preferred,member_path,keys)
        filename_stem=catalog_legacy_member(filename_stem,preferred,member_path)
        filename_stem=catalog_scan_label(filename_stem,preferred,member_path)
        filename_stem=vintage_scan_stem(filename_stem,preferred,member_path)
        bracketdate=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\[((?:18|19|20)\d{2})\]((?:\s*\([^)]*\))*)',filename_stem,re.I)
        if bracketdate and not preferred.get('source_only') and title_key(bracketdate[1]) in keys:
            n=comicvine.number(bracketdate[2]);y=bracketdate[3]
            if n in preferred['numbers'] and y in ((preferred.get('issue_year_options') or {}).get(n) or []):filename_stem=f'{bracketdate[1]} {n} ({y}){bracketdate[4]}'
        pubmonth=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+\[([^]]+)\]\s*\((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)(?:\s+c2c)?',filename_stem,re.I)
        if pubmonth and not preferred.get('source_only') and title_key(pubmonth[1]) in keys:
            n=comicvine.number(pubmonth[2]);y=pubmonth[4];route=(preferred.get('issue_targets') or {}).get(n) or preferred
            if n in preferred['numbers'] and y in ((preferred.get('issue_year_options') or {}).get(n) or []) and same_scan_publisher(pubmonth[3],route['publisher']):filename_stem=f'{pubmonth[1]} {n} ({y}){pubmonth[5]}'
        filename_stem=normalize_complete_run_scan(filename_stem,preferred,member_path)
        if member_context(member_path,preferred,require_dates=True):
            bracket=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+of\s+0*(\d+)\s+\[((?:18|19|20)\d{2})\]((?:\s*\([^)]*\))*)',filename_stem,re.I)
            if bracket and title_key(bracket[1]) in keys:
                n=comicvine.number(bracket[2])
                if n in preferred['numbers'] and total_agrees(n,bracket[3]) and bracket[4] in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    filename_stem=f'{bracket[1]} {n} (of {bracket[3]}) ({bracket[4]}){bracket[5]}'
            # A full, dated catalog run can use its series-start year on
            # every filename. Accept the uniquely known next-year issue only
            # when no conflicting embedded date is present, not arbitrary
            # year errors, partial bundles, or ambiguous catalog issues.
            repeated_year=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*(?:\(of\s+0*(\d+)\)\s*)?\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)',filename_stem,re.I)
            if repeated_year and title_key(repeated_year[1]) in keys and not meta.get('year'):
                n=comicvine.number(repeated_year[2]);known=(preferred.get('issue_years') or {}).get(n)
                options=(preferred.get('issue_year_options') or {}).get(n) or []
                if n in preferred['numbers'] and known==str(preferred['year']+1) and options==[known] and repeated_year[4]==str(preferred['year']) and total_agrees(n,repeated_year[3]):
                    filename_stem=f'{repeated_year[1]} {n} ({known}){repeated_year[5]}'
        # Strict parent-range proof for a bare numbered filename.
        only=re.fullmatch(r'#\s*0*(\d+(?:\.\d+)?)',filename_stem)
        if only and member_context(member_path,preferred):
            n=comicvine.number(only[1]);actual=(preferred.get('issue_years') or {}).get(n)
            if n in preferred['numbers'] and actual and actual in ((preferred.get('issue_year_options') or {}).get(n) or []):
                filename_stem=f"{preferred['title']} #{n} ({actual})"
        # Remove only known scanner labels when exact catalog identity,
        # issue and date can be checked. Publisher tags remain evidence.
        annotated=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*(?:\(of\s+0*(\d+)\)\s*)?\[([^\[\]]{1,80})\]\s*\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)(?:\s+c2c)?',filename_stem,re.I)
        if annotated and not preferred.get('source_only') and title_key(annotated[1]) in keys:
            n=comicvine.number(annotated[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and annotated[5] in ((preferred.get('issue_year_options') or {}).get(n) or []) and same_scan_publisher(annotated[4],route['publisher']) and total_agrees(n,annotated[3]):
                filename_stem=f'{annotated[1]} {n} ({annotated[5]}) ({annotated[4]}){annotated[6]}'
        imprint=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(([^()]+?)\s+((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)(?:\s+copy)?',filename_stem,re.I)
        if imprint and not preferred.get('source_only') and title_key(imprint[1]) in keys:
            n=comicvine.number(imprint[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n):
                if imprint[4] not in ((preferred.get('issue_year_options') or {}).get(n) or []) or not same_scan_publisher(imprint[3],route['publisher']):return None
                filename_stem=f'{imprint[1]} {n} ({imprint[4]}) ({imprint[3]}){imprint[5]}'
        # A publisher-only square-bracket tag on a dated catalog issue
        # is independent publisher evidence, not part of the title.
        pubtag=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+\[([^\[\]\r\n]{1,80})\]',filename_stem,re.I)
        if pubtag and not preferred.get('source_only') and title_key(pubtag[1]) in keys:
            n=comicvine.number(pubtag[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            actual=(preferred.get('issue_years') or {}).get(n)
            if (n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and actual
                and comicvine.publisher(pubtag[3])==comicvine.publisher(route['publisher'])):
                filename_stem=f'{pubtag[1]} {n} ({actual}) ({pubtag[3]})'
        repeated=re.fullmatch(r'(.+?)\s+\[((?:18|19|20)\d{2})\]\s+((?:#|Issue\s+)?0*\d+(?:\.\d+)?\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*)',filename_stem,re.I)
        if repeated and title_key(repeated[1]) in keys and repeated[2]==str(preferred['year']):
            filename_stem=f'{repeated[1]} {repeated[3]}'
        braces=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*((?:\([^)]*\)\s*)*)\{([A-Za-z][A-Za-z0-9 _.-]{0,63})\}\s*((?:\s*\([^)]*\))*)',filename_stem,re.I)
        if braces and title_key(braces[1]) in keys:
            n=comicvine.number(braces[2])
            # The pack must advertise the exact issue; the final year and
            # publisher gates still validate everything else.
            if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n):
                filename_stem=f'{braces[1]} {n} {braces[3].strip()} ({braces[4]}){braces[5]}'.replace('  ',' ')
    # Filename fallback is deliberately exact and only for explicitly numbered issues.
    m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)\s*0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',filename_stem,re.I)
    if m:
        if title and not same_title(title,m[1]):return None
        if num and num!=comicvine.number(m[2]):return None
        if not date_agrees(m[1],m[2],m[3]):return None
        filename_year=m[3]
        title=title or m[1];num=num or comicvine.number(m[2]);year=year or m[3]
    if preferred:
        # An explicitly verified pack supplies its exact series and permitted
        # numbers. Filename shorthand is allowed only within that identity.
        if not m:
            # Normalize punctuation between scanner tags. Numeric (04) before
            # an explicit year is a run-size label, not an issue or year.
            stem=filename_stem
            stem=re.sub(r'(?<=\))\s*\.\s*(?=\()', ' ', stem)
            # A scan page-count label after the year is not an issue
            # number. Require exact known title, issue and catalog year.
            pages=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)\s+[1-9]\d{0,3}p(?:g)?((?:\s*\([^)]*\))*)',stem,re.I)
            if pages and not preferred.get('source_only') and title_key(pages[1]) in keys:
                n=comicvine.number(pages[2]);y=pages[3]
                if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    stem=f'{pages[1]} {n} ({y}){pages[4]}'
            # Translated graphic albums may label a tome T01 and list two
            # alternate story titles. Only accept a full catalog story-title
            # component unique to this issue, never fuzzy matching.
            tome=re.fullmatch(r'(.+?)\s+[-–—]\s+T0*(\d+)\s+[-–—]\s+(.+?)\s*\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)',stem,re.I)
            if tome and not preferred.get('source_only') and title_key(tome[1]) in keys:
                n=comicvine.number(tome[2]);y=tome[4]
                titles=preferred.get('issue_titles') or {}
                known=comicvine.norm(titles.get(n,''))
                options=(preferred.get('issue_year_options') or {}).get(n) or []
                actual=(preferred.get('issue_years') or {}).get(n)
                components={comicvine.norm(x) for x in re.split(r'\s+--\s+',tome[3])}
                exact=known and known in components and sum(comicvine.norm(t)==known for t in titles.values())==1
                if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and exact:
                    if y in options:stem=f'{tome[1]} {n} ({y}){tome[5]}'
                    elif (actual and options==[actual] and y==str(preferred['year']) and actual==str(int(y)+1)
                          and re.search(r'(?i)\(digital\)',tome[5]) and not meta.get('year')):
                        stem=f'{tome[1]} {n} ({actual}){tome[5]}'
            # Legacy cover-to-cover scan marker may sit between the
            # issue number and parenthesized year. Require the exact
            # catalog series, number and allowed year before ignoring it.
            ctc=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+(?:ctc|c2c)\s*(\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*)',stem,re.I)
            if ctc and not preferred.get('source_only') and title_key(ctc[1]) in keys:
                n=comicvine.number(ctc[2]);y=ctc[4]
                if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    stem=f'{ctc[1]} {n} {ctc[3]}'
            trailing_scan=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)\s+(?:ctc|c2c)((?:\s*\([^)]*\))*)',stem,re.I)
            if trailing_scan and not preferred.get('source_only') and title_key(trailing_scan[1]) in keys:
                n=comicvine.number(trailing_scan[2]);y=trailing_scan[3]
                if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    stem=f'{trailing_scan[1]} {n} ({y}){trailing_scan[4]}'
            subtitle_pages=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+[-–—:]\s+([A-Za-zÀ-ÿ][^0-9()\[\]#\r\n]{0,119})\s*\(((?:18|19|20)\d{2})\)\s+[1-9]\d{0,3}p(?:g)?((?:\s*\([^)]*\))*)',stem,re.I)
            if subtitle_pages and member_context(member_path,preferred,require_dates=True) and title_key(subtitle_pages[1]) in keys:
                n=comicvine.number(subtitle_pages[2]);y=subtitle_pages[4]
                if n in preferred['numbers'] and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    stem=f'{subtitle_pages[1]} {n} ({y}){subtitle_pages[5]}'
            # Date-prefixed catalog scans, e.g. YYYYMM Title v1 001.
            # Only use an exact matched catalog issue and a valid calendar month.
            dated=re.fullmatch(r'((?:18|19|20)\d{2})(0[1-9]|1[0-2])\s+(.+?)\s+v(?:ol(?:ume)?\.?)?\s*0*1\s+0*(\d+(?:\.\d+)?)',stem,re.I)
            if dated and not preferred.get('source_only') and title_key(dated[3]) in keys:
                n=comicvine.number(dated[4]); y=dated[1]
                if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and y in ((preferred.get('issue_year_options') or {}).get(n) or []):
                    stem=f'{dated[3]} {n} ({y})'

            # Graphic albums put a distinct story subtitle after the number.
            # Require exact series identity and a catalog-confirmed issue
            # number/year before separating the descriptive subtitle.
            album=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+[-–—:]\s+(.+?)\s*(\((?:18|19|20)\d{2}\)(?:\s*\([^)]*\))*)',stem,re.I)
            if album and title_key(album[1]) in keys:
                n=comicvine.number(album[2]);y=re.search(r'(?:18|19|20)\d{2}',album[4])[0]
                options=(preferred.get('issue_year_options') or {}).get(n) or []
                # A previously verified source-only numbered pack can also
                # have issue subtitles. Require the exact advertised series,
                # permitted number, source proof and date inside its range.
                source_album=bool(preferred.get('source_only') and preferred.get('source_verified')
                    and n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n)
                    and not options and preferred['year']<=int(y)<=preferred['end_year'])
                if y in options or source_album:
                    stem=f'{album[1]} {n} {album[4]}'

            # Older scans may put the explicit date after a scanner tag.
            # Only accept this narrow known form for a source-verified pack.
            if preferred.get('source_verified'):
                legacy=re.fullmatch(r'(.+?\s+(?:#|Issue\s+)?0*\d+(?:\.\d+)?)\s*((?:\([^)]*\)\s*)+)\s*((?:18|19|20)\d{2})\s*(?:-\s*Lead Souvenir)?',stem,re.I)
                if legacy:stem=f'{legacy[1]} ({legacy[3]}) {legacy[2].strip()}'
            shorthand=re.fullmatch(r'(.+?\s+(?:#|Issue\s+)?0*\d+(?:\.\d+)?)\s*\(0*(\d{1,3})\)\s*(\((?:18|19|20)\d{2}\).*)',stem,re.I)
            if shorthand:
                # Explicit alternate printed numbering in the verified
                # Radioactive Man volume is distinct from a run-total tag.
                # The primary sequential issue and publication year must
                # match the exact catalog; no other numeric tag is ignored.
                alt=re.fullmatch(r'(.+?)\s+0*(\d+)\s*\(0*(\d+)\)\s*(\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*)',stem,re.I)
                alt_numbers={'1':'100','2':'222','3':'136','4':'4','5':'575','6':'106','7':'7','8':'8','9':'197'}
                if (alt and comicvine.publisher(preferred.get('publisher'))=='bongo' and preferred.get('year')==2000
                    and title_key(preferred.get('canonical_title'))=='bongocomicspresentsradioactiveman'
                    and title_key(alt[1])=='radioactiveman' and alt_numbers.get(comicvine.number(alt[2]))==comicvine.number(alt[3])
                    and comicvine.number(alt[2]) in preferred['numbers'] and alt[5] in ((preferred.get('issue_year_options') or {}).get(comicvine.number(alt[2])) or [])
                    and not preferred.get('source_only')):
                    stem=f'{alt[1]} {alt[2]} {alt[4]}';shorthand=None
            if shorthand:
                # Source-only plans know the advertised subset, not the full
                # series size. A larger printed total is not a contradiction.
                total=int(shorthand[2])
                if preferred.get('source_only') and total>=max((int(n) for n in preferred['numbers'] if n.isdigit()),default=1):
                    stem=f'{shorthand[1]} {shorthand[3]}'
                else:stem=f'{shorthand[1]} (of {total}) {shorthand[3]}'
            # A year can be a standalone parenthesized tag after the
            # imprint or scan label rather than the first tag. Require
            # exactly one standalone year, exact title and issue number.
            tagged=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*((?:\s*\([^)]*\))+)',stem,re.I)
            if tagged and title_key(tagged[1]) in keys:
                tags=[t.strip() for t in re.findall(r'\(([^)]*)\)',tagged[3])]
                years=[t for t in tags if re.fullmatch(r'(?:18|19|20)\d{2}',t)]
                counts=[t for t in tags if re.fullmatch(r'(?i)of\s+\d+',t)]
                if len(years)==1 and len(counts)<=1:
                    other=[t for t in tags if t not in years+counts]
                    stem=f'{tagged[1]} {tagged[2]}' + (f' ({counts[0]})' if counts else '') + f' ({years[0]})' + ''.join(f' ({t})' for t in other)
            bare=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*(?:\(of\s+0*(\d+)\)\s*)?\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',stem,re.I)
            if bare and title_key(bare[1]) in keys:
                if not total_agrees(comicvine.number(bare[2]),bare[3]):return None
                if title and not same_title(title,bare[1]):return None
                if num and num!=comicvine.number(bare[2]):return None
                if not date_agrees(bare[1],bare[2],bare[4]):return None
                filename_year=bare[4]
                title=title or bare[1];num=num or comicvine.number(bare[2]);year=year or bare[4]
        if not m and (not title or not num or not year):
            # Some members have no ComicInfo and use an exact advertised
            # volume qualifier followed by a hyphen-delimited issue number.
            # Accept only when both title and volume match the verified pack,
            # then derive the publication year from its unique catalog entry.
            stem=filename_stem
            label=re.fullmatch(r'(.+?)\s+v(?:ol(?:ume)?\.?)?\s*0*(\d+)[\s_-]+0*(\d+(?:\.\d+)?)',stem,re.I)
            advertised=re.search(r'\s+v(?:ol(?:ume)?\.?)?\s*0*(\d+)\s*$',preferred['title'],re.I)
            if label and advertised and label[2]==advertised[1] and title_key(label[1]) in keys:
                n=comicvine.number(label[3]);catalog_year=(preferred.get('issue_years') or {}).get(n)
                if n not in preferred['numbers'] or not catalog_year:return None
                if title and not same_title(title,label[1]):return None
                if num and num!=n:return None
                if year and year!=catalog_year:return None
                title=title or label[1];num=num or n;year=year or catalog_year
        if not title or not num or not year:
            # Edition/scanner labels may follow an issue number with no date.
            # Use an exact known issue year, never infer one from scanner text.
            number_stem=re.sub(r'\s+of\s+(\d+)(?=\s*(?:\(|$))',r' (of \1)',filename_stem,flags=re.I)
            number_only=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*(?:\(of\s+0*(\d+)\)\s*)?((?:\s*\([^)]*\))*)',number_stem,re.I)
            if number_only and title_key(number_only[1]) in keys and not re.search(r'\((?:18|19|20)\d{2}\)',number_only[4] or ''):
                n=comicvine.number(number_only[2]);catalog_year=(preferred.get('issue_years') or {}).get(n)
                # A catalog can know a unique issue publication year but
                # not its exact date. Accept the undated scan only with a
                # dated complete-run directory and exact catalog identity.
                options=(preferred.get('issue_year_options') or {}).get(n) or []
                if not catalog_year and len(options)==1 and n in preferred['numbers'] and (member_context(member_path,preferred,require_dates=True) or (preferred.get('source_verified') and preferred['year']==preferred['end_year'] and options==[str(preferred['year'])] and member_context(member_path,preferred))):
                    catalog_year=options[0]
                if not total_agrees(n,number_only[3]):return None
                if title and not same_title(title,number_only[1]):return None
                if num and num!=n:return None
                if n in preferred['numbers'] and (year or catalog_year or preferred.get('source_verified')):title=title or number_only[1];num=num or n;year=year or catalog_year or ''
        route=(preferred.get('issue_targets') or {}).get(num) or preferred
        known_options=(preferred.get('issue_year_options') or {}).get(num) or []
        canonical=(preferred.get('issue_years') or {}).get(num)
        if (preferred.get('catalog_copublished') and embedded_identity(num) and canonical==filename_year==str(preferred['year'])
            and year==str(preferred['year']-1) and member_context(member_path,preferred,require_dates=True)
            and (not meta.get('volume') or str(meta['volume'])==str(preferred['year']))):
            year=canonical
        # Series start-year tags can be repeated in the filename and XML.
        # Prefer the unique catalog date for the exact numbered member
        # when the XML volume also identifies the correct start year.
        if (canonical and known_options==[canonical] and filename_year==year==str(preferred['year'])
            and canonical==str(preferred['year']+1) and embedded_identity(num)
            and str(meta.get('volume') or '')==str(preferred['year'])):
            year=canonical
        late_year=(embedded_identity(num) and filename_year==str(preferred['year'])
                   and year==str(preferred['end_year']+1) and not known_options
                   and str(meta.get('year') or '')==year)
        # A source-only pack may advertise the previous year. Permit a
        # single following-year issue only when its filename and complete
        # embedded identity independently agree; never infer it from a label.
        source_late_year=bool(preferred.get('source_only') and preferred.get('source_verified')
            and num in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(num)
            and not known_options and not canonical and filename_year==year==str(preferred['end_year']+1)
            and meta.get('series') and title_key(meta['series']) in keys
            and comicvine.number(meta.get('issue_number'))==num and str(meta.get('year') or '')==year
            and meta.get('publisher') and comicvine.publisher(meta['publisher'])==comicvine.publisher(route['publisher']))
        late_year=late_year or source_late_year or source_catalog_late
        year_ok=(bool(re.fullmatch(r'(?:18|19|20)\d{2}',year)) and preferred['year']<=int(year)<=preferred['end_year'] and (not known_options or year in known_options)) or (not year and preferred.get('source_verified') and not known_options) or late_year
        if title and num and year_ok and title_key(title) in keys and num in preferred['numbers'] and (not pub or comicvine.publisher(pub)==comicvine.publisher(route['publisher']) or verified_original_publisher(meta,route['publisher'],route['series'],num,year)):
            if not re.search(r'(?i)\b(?:tpb|omnibus|compendium|complete collection|cover gallery|preview|ashcan)\b',name):
                canonical=(preferred.get('issue_years') or {}).get(num)
                if canonical and year in ((preferred.get('issue_label_years') or {}).get(num) or []):year=canonical
                return {'publisher':route['publisher'],'series':route['series'],'number':num,'year':year,'verified_bundle_titles':sorted(keys),**({'source_verified':True,'source_page':preferred['source_page']} if preferred.get('source_verified') else {}),**({'bundle_late_year':True} if late_year else {})}
        return None
    if not title or not num or not re.fullmatch(r'(?:18|19|20)\d{2}',year):return None
    if re.search(r'(?i)\b(?:tpb|omnibus|compendium|complete collection|cover gallery|preview|ashcan)\b',name):return None
    _,series_year=comicvine.clean_series(title)
    volume=meta.get('volume');series_year=series_year or (int(volume) if re.fullmatch(r'(?:18|19|20)\d{2}',str(volume or '')) else None)
    rows=[r for r in series_rows if title_key(r['series'])==title_key(title) and r['file_count']>0 and r['publisher'].casefold() not in ('extras','doubles','unknown','unorganized','#dubs','#unorganized') and (not pub or comicvine.publisher(pub)==comicvine.publisher(r['publisher'])) and (not series_year or r['start_year']==series_year) and (not r['start_year'] or r['start_year']<=int(year))]
    if len(rows)!=1:return None
    r=rows[0];return {'publisher':r['publisher'],'series':r['series'],'number':num,'year':year}

def validate_members(z):
    infos=z.infolist()
    if len(infos)>MAX_MEMBERS:raise ValueError('Bundle contains too many entries')
    total=0;seen=set();files=[]
    for i in infos:
        p=pathlib.PurePosixPath(i.filename)
        mode=(i.external_attr>>16)&0xFFFF
        if p.is_absolute() or '..' in p.parts or '\\' in i.filename or ':' in i.filename or stat.S_ISLNK(mode) or i.flag_bits&1:raise ValueError('Unsafe ZIP entry')
        if i.is_dir():continue
        key=i.filename.casefold()
        if key in seen:raise ValueError('Duplicate ZIP entry')
        seen.add(key); total+=i.file_size
        if total>MAX_UNCOMPRESSED or i.file_size>MAX_MEMBER or (i.file_size>1048576 and i.file_size>max(1,i.compress_size)*200):raise ValueError('Oversized ZIP entry')
        if p.suffix.lower() in EXT and i.file_size:files.append(i)
    if not files:raise ValueError('ZIP has no individual comic files')
    return files

def redundant_collection_candidate(name,preferred):
    # Only an explicitly marked collection of the exact same full numbered
    # run. A partial issue pack or unrelated TPB must never be discarded.
    if not preferred or len(set((preferred.get('issue_segments') or {}).values()))!=1:return False
    nums=preferred.get('numbers') or []
    if set(nums)!={str(i) for i in range(1,len(nums)+1)} or not nums:return False
    if any((preferred.get('issue_totals') or {}).get(n)!=len(nums) for n in nums):return False
    stem=pathlib.PurePosixPath(name).stem
    m=re.fullmatch(r'(.+?)\s*((?:\s*\([^)]*\))+)',stem)
    if not m:return False
    tags=[t.strip() for t in re.findall(r'\(([^)]*)\)',m[2])]
    if not any(t.casefold() in ('tpb','trade paperback','collected edition','collection') for t in tags):return False
    keys={title_key(preferred.get(k)) for k in ('title','canonical_title','series') if preferred.get(k)}
    years=[int(t) for t in tags if re.fullmatch(r'(?:18|19|20)\d{2}',t)]
    return title_key(m[1]) in keys and (not years or all(preferred['year']<=y<=preferred['end_year'] for y in years))

def repeated_tag_targets(entries,preferred):
    if not preferred or preferred.get('source_only'):return {}
    nums=set(preferred['numbers']);segments=preferred.get('issue_segments') or {};totals=preferred.get('issue_totals') or {}
    if len(nums)<3 or len(set(segments.values()))!=1 or set(segments)!=nums or any(totals.get(n)!=len(nums) for n in nums):return {}
    if len(entries)!=len(nums):return {}
    keys=bundle_keys(preferred);parsed={};wrong=[];stories=set()
    # A shorthand embedded series may omit only the explicit Book/Vol
    # qualifier of the exact full-volume catalog title.
    base=title_key(re.sub(r'\s+(?:book|vol(?:ume)?\.?)\s+[ivxlcdm0-9]+$','',preferred.get('canonical_title',''),flags=re.I))
    for candidate in entries:
        name,meta=candidate['name'],candidate['meta']
        m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+)\s*\(((?:18|19|20)\d{2})\)(?:\s*\([^)]*\))*',pathlib.PurePosixPath(name).stem,re.I)
        if not m or title_key(m[1]) not in keys:return {}
        n=comicvine.number(m[2]);y=m[3]
        if n not in nums or n in parsed:return {}
        allowed=(preferred.get('issue_year_options') or {}).get(n) or []
        if not preferred['year']<=int(y)<=preferred['end_year'] or (allowed and y not in allowed):return {}
        route=(preferred.get('issue_targets') or {}).get(n) or preferred
        actual=comicvine.number(meta.get('issue_number'))
        if candidate.get('target'):
            parsed[n]=candidate;continue
        if not actual or actual==n or not meta.get('series') or title_key(meta['series']) not in keys|{base}:return {}
        if not meta.get('publisher') or comicvine.publisher(meta['publisher'])!=comicvine.publisher(route['publisher']):return {}
        if str(meta.get('volume') or '')!=str(preferred['year']) or (meta.get('year') and str(meta['year'])!=y):return {}
        story=comicvine.norm(meta.get('issue_title'))
        if not story or story in stories:return {}
        stories.add(story);wrong.append((n,y,actual,candidate,route));parsed[n]=candidate
    if set(parsed)!=nums or len(wrong)<2 or len({a for _,_,a,_,_ in wrong})!=1:return {}
    default=wrong[0][2]
    if default not in parsed or not parsed[default].get('target'):return {}
    # The repeated tag is the already independently matched issue number.
    # All advertised issue numbers are present once and each contradictory
    # member contains a unique story title and independently matching volume
    # and publisher. Preserve exact original metadata for a verification
    # gate when moving the file.
    out={}
    for n,y,actual,c,route in wrong:
        out[c['name']]={'publisher':route['publisher'],'series':route['series'],'number':n,'year':y,'verified_bundle_titles':sorted(keys|{base}),'bundle_tag_override':{k:c['meta'].get(k) for k in ('series','issue_number','volume','publisher','issue_title','year')},**({'source_verified':True,'source_page':preferred['source_page']} if preferred.get('source_verified') else {})}
    return out

def verified_digital_duplicates(entries,preferred,compare):
    if not preferred or preferred.get('source_only') or not compare:return {}
    keys=bundle_keys(preferred);out={}
    for c in entries:
        if c.get('target') or not member_context(c.get('member_path'),preferred,require_dates=True):continue
        m=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))+)',pathlib.PurePosixPath(c['name']).stem,re.I)
        if not m or title_key(m[1]) not in keys or int(m[3])<=preferred['end_year'] or not re.search(r'(?i)\(digital(?:[- ][^)]*)?\)',m[4]):continue
        n=comicvine.number(m[2])
        if n not in preferred['numbers']:continue
        meta=c['meta']
        if any(meta.get(k) for k in ('series','issue_number','publisher','year','volume')):continue
        siblings=[x for x in entries if x.get('target') and x['target'].get('number')==n and x['target'].get('year') in ((preferred.get('issue_year_options') or {}).get(n) or [])]
        if len(siblings)!=1:continue
        try:
            if compare(c['path'],siblings[0]['path']):out[c['name']]=siblings[0]['target']
        except (OSError,ValueError,RuntimeError,KeyError,TimeoutError):pass
    return out

def import_zip(z,stage_dir,db,metadata,filing,validate,preferred=None,quality=None,bonus_resolver=None,duplicate_compare=None,identity_resolver=None):
    members=validate_members(z)
    # Staged members are bounded by validate_members. Keep only temporary
    # copies until the best full copy of each exact issue is selected.
    if shutil.disk_usage(stage_dir).free<sum(i.file_size for i in members)+MAX_MEMBER:
        raise ValueError('Not enough free space to compare bundle members')
    with db() as c:series=[dict(r) for r in c.execute('SELECT publisher,series,start_year,file_count FROM series_stats')]
    results=[];counts=collections.Counter();successful=set();cover_extras=[];collection_extras=[];groups={};paths=set();entries=[]
    def add(name,state,reason,metrics=None):
        counts[state]+=1;row={'name':name,'status':state,'reason':reason}
        if metrics:row['quality']=metrics
        results.append(row)
    def key_for(t):return (t['publisher'],t['series'],t['number'])
    try:
        for i in members:
            name=pathlib.PurePosixPath(i.filename).name[:240]
            if redundant_collection_candidate(name,preferred):
                collection_extras.append(name);continue
            if re.search(r'(?i)\b(?:variant(?: cover)?|cover)\s+only\b',name):
                cover_extras.append((name,target_for({},name,series,preferred)));continue
            path=None
            try:
                with tempfile.NamedTemporaryFile(dir=stage_dir,prefix='.bundle-',suffix=pathlib.PurePosixPath(i.filename).suffix.lower(),delete=False) as f:
                    path=pathlib.Path(f.name);paths.add(path)
                    with z.open(i) as src:
                        remaining=i.file_size
                        while remaining:
                            chunk=src.read(min(remaining,1024**2))
                            if not chunk:raise ValueError('Truncated member')
                            f.write(chunk);remaining-=len(chunk)
                        if src.read(1):raise ValueError('Unexpected extra member bytes')
                with path.open('rb') as f:magic=f.read(512)
                actual=('.cb7' if magic.startswith(b'7z\xbc\xaf\x27\x1c') else
                        '.cbr' if magic.startswith(b'Rar!\x1a\x07') else
                        '.pdf' if magic.startswith(b'%PDF-') else
                        '.cbt' if magic[257:262]==b'ustar' else
                        '.cbz' if zipfile.is_zipfile(path) else None)
                if actual and path.suffix!=actual:
                    renamed=path.with_suffix(actual)
                    os.link(path,renamed);paths.add(renamed)
                    path.unlink();paths.discard(path);path=renamed
                st=path.stat();meta=metadata(str(path),st.st_mtime_ns,st.st_size)
                target=target_for(meta,name,series,preferred,member_path=i.filename)
                if not target and preferred and identity_resolver:
                    target=identity_resolver(path,meta,name,preferred)
                if not target and preferred and bonus_resolver:
                    target=bonus_resolver(meta,name,preferred)
                entries.append({'name':name,'path':path,'target':target,'meta':meta,'member_path':i.filename})
            except (OSError,ValueError,zipfile.BadZipFile,RuntimeError):
                add(name,'invalid','Unreadable or invalid archive member')
                if path:path.unlink(missing_ok=True);paths.discard(path)
        overrides=repeated_tag_targets(entries,preferred)
        overrides.update(verified_digital_duplicates(entries,preferred,duplicate_compare))
        for candidate in entries:
            name=candidate['name'];path=candidate['path'];target=candidate['target'] or overrides.get(name)
            if not target:
                add(name,'unmatched','No unique existing series and issue identity')
                path.unlink(missing_ok=True);paths.discard(path);continue
            candidate['target']=target;groups.setdefault(key_for(target),[]).append(candidate)
        for key,candidates in groups.items():
            # Single copies retain the existing inexpensive filing path.
            # For duplicates compare original resolution and completeness.
            valid=[];rejected=[]
            for candidate in candidates:
                try:
                    validate(candidate['path'])
                except (OSError,ValueError,RuntimeError,KeyError,TimeoutError):
                    rejected.append((candidate,'invalid','Unreadable or invalid archive member'));continue
                if quality and len(candidates)>1:
                    try:candidate['quality']=quality(candidate['path'])
                    except (OSError,ValueError,RuntimeError,KeyError,TimeoutError):
                        candidate['quality']=None
                valid.append(candidate)
            maxpages=max(((x.get('quality') or {}).get('pages',0) for x in valid),default=0)
            def rank(x):
                q=x.get('quality') or {};n=q.get('pages',0)
                # Very short scans lose to more complete copies. Similar
                # page counts may differ due to covers/ads; resolution wins.
                complete=bool(n and n>=max(1,maxpages-max(2,int(maxpages*.15))))
                digital=bool(re.search(r'(?i)(?:\b(?:digital|web rip|webrip)\b)',x['name']))
                return (complete,q.get('resolution',0),n,digital)
            valid.sort(key=rank,reverse=True)
            winner=None;already=False
            for candidate in valid:
                try:
                    filing(candidate['path'],candidate['target'])
                    winner=candidate;successful.add(key)
                    add(candidate['name'],'imported',f"{key[1]} #{key[2]}",candidate.get('quality'));break
                except ValueError as e:
                    if 'already present' in str(e) or 'already exists' in str(e):
                        winner=candidate;already=True;successful.add(key);add(candidate['name'],'duplicate','Issue already owned',candidate.get('quality'));break
                    rejected.append((candidate,'unmatched',str(e)[:160]))
                except (OSError,RuntimeError):
                    rejected.append((candidate,'invalid','Could not verify or index file'))
            if winner:
                for candidate in candidates:
                    if candidate is winner:continue
                    add(candidate['name'],'duplicate','Issue already owned' if already else 'Alternate scan skipped; selected more complete/higher-ranked readable copy',candidate.get('quality'))
            else:
                for candidate,state,reason in rejected:add(candidate['name'],state,reason,candidate.get('quality'))
            for candidate in candidates:
                candidate['path'].unlink(missing_ok=True);paths.discard(candidate['path'])
        for name,t in cover_extras:
            key=key_for(t) if t else None
            state='ignored' if key in successful else 'unmatched'
            add(name,state,'Cover-only extra; full issue filed or already owned' if state=='ignored' else 'Cover-only extra without a verified full issue')
        missing_expected=[]
        if collection_extras or any(t.get('verified_cross_series_bonus') for c in entries if (t:=c.get('target'))):
            expected=set()
            for n in preferred['numbers']:
                route=(preferred.get('issue_targets') or {}).get(n) or preferred
                expected.add((route['publisher'],route['series'],n))
            # Existing exact numbered issues count as accounted for, even
            # when they were not repeated in this particular archive.
            with db() as c:
                for pub,ser,n in expected-successful:
                    for r in c.execute('SELECT id,publisher,series,title,year,format FROM comics WHERE publisher=? AND series=?',(pub,ser)):
                        ident=comicvine.identity(dict(r),{})
                        options=(preferred.get('issue_year_options') or {}).get(n) or []
                        if ident and ident[3]==n and (not options or not ident[4] or str(ident[4]) in options):
                            successful.add((pub,ser,n));break
            complete=expected<=successful
            if not complete and any(t.get('verified_cross_series_bonus') for c in entries if (t:=c.get('target'))):
                missing_expected=[n for _,_,n in sorted(expected-successful)]
                add('Advertised bundle','ignored','Source did not contain the expected issue(s): '+', '.join(missing_expected))
            for name in collection_extras:
                add(name,'ignored' if complete else 'unmatched','Redundant collected edition; all numbered issues accounted for' if complete else 'Collected edition retained; numbered run is incomplete')
        return {'counts':dict(counts),'items':results,**({'missing_expected':missing_expected} if missing_expected else {})}
    finally:
        for path in paths:path.unlink(missing_ok=True)

def receive(stream,n,data_dir,stage_dir,db,metadata,filing,validate):
    if not 0<n<=MAX_UPLOAD or shutil.disk_usage(data_dir).free<n+MAX_MEMBER:raise ValueError('Upload exceeds available storage')
    if not LOCK.acquire(False):raise Busy()
    try:
        with tempfile.TemporaryFile(dir=data_dir) as f:
            remaining=n
            while remaining:
                chunk=stream.read(min(remaining,1024**2))
                if not chunk:raise ValueError('Incomplete ZIP upload')
                f.write(chunk);remaining-=len(chunk)
            f.seek(0)
            with zipfile.ZipFile(f) as z:return import_zip(z,stage_dir,db,metadata,filing,validate)
    finally:LOCK.release()
