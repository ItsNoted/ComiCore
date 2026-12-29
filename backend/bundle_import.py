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
    # Catalog-confirmed shorthand aliases. Scope to the exact publisher,
    # title and start year; arbitrary title prefixes are not aliases.
    aliases={
        ('dccomics',2011,'brightestdayaftermaththesearchforswampthing'):'Brightest Day Aftermath - The Search',
        ('bongo',2000,'bongocomicspresentsradioactiveman'):'Radioactive Man',
    }
    alias=aliases.get((comicvine.publisher(preferred.get('publisher')),preferred.get('year'),title_key(preferred.get('canonical_title'))))
    if alias and not preferred.get('source_only'):keys.add(title_key(alias))
    return keys

def same_scan_publisher(label,publisher):
    a,b=comicvine.publisher(label),comicvine.publisher(publisher)
    return a==b or (a,b) in {('goldkey','western'),('oni','onipress')}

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

def member_context(member_path,preferred):
    if not member_path or not preferred or preferred.get('source_only'):return False
    # Number-only names need independent exact full series/range evidence
    # in their parent directory, scoped to a complete known volume.
    parent=pathlib.PurePosixPath(member_path).parent.name
    m=re.fullmatch(r'(.+?)\s+#?0*(\d+)\s*[-–—]\s*0*(\d+)(?:\s*\((?:18|19|20)\d{2}(?:[-–](?:18|19|20)\d{2})?\))?',parent)
    if not m:return False
    nums=set(preferred.get('numbers',[]))
    if not nums or len(nums)>1000 or int(m[3])<int(m[2]) or int(m[3])-int(m[2])>1000:return False
    return (title_key(m[1]) in bundle_keys(preferred) and nums=={str(n) for n in range(int(m[2]),int(m[3])+1)}
        and len(set((preferred.get('issue_segments') or {}).values()))==1
        and all((preferred.get('issue_totals') or {}).get(n)==len(nums) for n in nums))

def target_for(meta,name,series_rows,preferred=None,member_path=None):
    title=meta.get('series'); num=comicvine.number(meta.get('issue_number')); year=str(meta.get('year') or '');pub=meta.get('publisher');filename_year=None
    # The preflight has verified both the advertised and canonical title.
    # Compare exact aliases only, never arbitrary shared prefixes.
    keys=bundle_keys(preferred) if preferred else set()
    def same_title(a,b):
        ka,kb=title_key(a),title_key(b)
        return ka==kb or bool(preferred and ka in keys and kb in keys)
    source_catalog_late=False
    def total_agrees(n,total):
        if not total:return True
        total=int(total)
        if total in (len(preferred['numbers']),(preferred.get('issue_totals') or {}).get(n)):return True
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
        # Strict parent-range proof for a bare numbered filename.
        only=re.fullmatch(r'#\s*0*(\d+(?:\.\d+)?)',filename_stem)
        if only and member_context(member_path,preferred):
            n=comicvine.number(only[1]);actual=(preferred.get('issue_years') or {}).get(n)
            if n in preferred['numbers'] and actual and actual in ((preferred.get('issue_year_options') or {}).get(n) or []):
                filename_stem=f"{preferred['title']} #{n} ({actual})"
        # Remove only known scanner labels when exact catalog identity,
        # issue and date can be checked. Publisher tags remain evidence.
        annotated=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s+\[([^\[\]]{1,80})\]\s*\(((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)(?:\s+c2c)?',filename_stem,re.I)
        if annotated and not preferred.get('source_only') and title_key(annotated[1]) in keys:
            n=comicvine.number(annotated[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and annotated[4] in ((preferred.get('issue_year_options') or {}).get(n) or []) and same_scan_publisher(annotated[3],route['publisher']):
                filename_stem=f'{annotated[1]} {n} ({annotated[4]}) ({annotated[3]}){annotated[5]}'
        imprint=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(([^()]+?)\s+((?:18|19|20)\d{2})\)((?:\s*\([^)]*\))*)(?:\s+copy)?',filename_stem,re.I)
        if imprint and not preferred.get('source_only') and title_key(imprint[1]) in keys:
            n=comicvine.number(imprint[2]);route=(preferred.get('issue_targets') or {}).get(n) or preferred
            if n in preferred['numbers'] and (preferred.get('issue_segments') or {}).get(n) and imprint[4] in ((preferred.get('issue_year_options') or {}).get(n) or []) and same_scan_publisher(imprint[3],route['publisher']):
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
            pages=re.fullmatch(r'(.+?)\s+(?:#|Issue\s+)?0*(\d+(?:\.\d+)?)\s*\(((?:18|19|20)\d{2})\)\s+[1-9]\d{0,3}p((?:\s*\([^)]*\))*)',stem,re.I)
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
                if not total_agrees(n,number_only[3]):return None
                if title and not same_title(title,number_only[1]):return None
                if num and num!=n:return None
                if n in preferred['numbers'] and (year or catalog_year or preferred.get('source_verified')):title=title or number_only[1];num=num or n;year=year or catalog_year or ''
        route=(preferred.get('issue_targets') or {}).get(num) or preferred
        known_options=(preferred.get('issue_year_options') or {}).get(num) or []
        canonical=(preferred.get('issue_years') or {}).get(num)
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
        if title and num and year_ok and title_key(title) in keys and num in preferred['numbers'] and (not pub or comicvine.publisher(pub)==comicvine.publisher(route['publisher'])):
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

def import_zip(z,stage_dir,db,metadata,filing,validate,preferred=None,quality=None,bonus_resolver=None):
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
                if not target and preferred and bonus_resolver:
                    target=bonus_resolver(meta,name,preferred)
                entries.append({'name':name,'path':path,'target':target,'meta':meta})
            except (OSError,ValueError,zipfile.BadZipFile,RuntimeError):
                add(name,'invalid','Unreadable or invalid archive member')
                if path:path.unlink(missing_ok=True);paths.discard(path)
        overrides=repeated_tag_targets(entries,preferred)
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
        if collection_extras:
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
            for name in collection_extras:
                add(name,'ignored' if complete else 'unmatched','Redundant collected edition; all numbered issues accounted for' if complete else 'Collected edition retained; numbered run is incomplete')
        return {'counts':dict(counts),'items':results}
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
