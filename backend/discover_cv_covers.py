"""Exact issue cover fallback; persistent per-release cache and shared CV limits."""
import hashlib,io,json,os,pathlib,sqlite3,tempfile,time,urllib.request,urllib.parse
from PIL import Image,ImageOps,UnidentifiedImageError
import comicvine,source_releases,getcomics
import urllib.error
DIR=source_releases.CACHE.parent/'discover-cv-covers'
DIR.mkdir(mode=0o700,exist_ok=True)

def conn():
 c=sqlite3.connect(source_releases.CHECKS,timeout=5)
 c.execute('CREATE TABLE IF NOT EXISTS discover_cover_fallback(page TEXT PRIMARY KEY,value TEXT,retry_at INTEGER NOT NULL)');c.commit();return c

def cached():
 with conn() as c:
  return {page:v for page,raw in c.execute('SELECT page,value FROM discover_cover_fallback WHERE value IS NOT NULL') if (v:=json.loads(raw)) and (DIR/(pathlib.PurePosixPath(v['cover']).name)).is_file()}

def remember(page,value=None,delay=86400):
 with conn() as c:c.execute('INSERT OR REPLACE INTO discover_cover_fallback VALUES (?,?,?)',(page,json.dumps(value) if value else None,int(time.time()+delay)))

def exact_issue(items,vid,num,year):
 found=[i for i in items if isinstance(i,dict) and (i.get('volume') or {}).get('id')==vid and comicvine.number(i.get('issue_number'))==comicvine.number(num) and str(year) in (str(i.get('store_date') or '')[:4],str(i.get('cover_date') or '')[:4])]
 return found[0] if len(found)==1 and isinstance(found[0].get('id'),int) else None

def safe_image(url):
 if not isinstance(url,str):return False
 u=urllib.parse.urlsplit(url)
 return u.scheme=='https' and u.hostname in {'comicvine.gamespot.com','static.comicvine.com','comicvine1.cbsistatic.com','comicvine2.cbsistatic.com'} and not u.username and not u.password and u.port in (None,443) and not u.query and not u.fragment and '/uploads/' in u.path

def cover_for(item,resolve):
 page=item['page'];v=(source_releases.metadata().get(page) or {}).get('value')
 if not v or not isinstance(v.get('id'),int):
  v=resolve(item);source_releases.save_metadata(page,'matched',v)
 vid=v['id'];key=f"{vid}:{item['number']}";items=comicvine.cache_get('discover-cover-issues',key)
 if items is None:
  with comicvine.LOCK:
   r=comicvine.request('issues',{'filter':f"volume:{vid},issue_number:{item['number']}",'field_list':'id,issue_number,volume,cover_date,store_date,image','limit':25},publisher_name=v['publisher'])
  items=r.get('results',[]) if r.get('number_of_total_results',0)<=25 else []
  comicvine.cache_put('discover-cover-issues',key,items,30*86400 if items else 86400)
 issue=exact_issue(items,vid,item['number'],item['year'])
 if not issue:return None
 urls=(issue.get('image') or {});url=next((urls[k] for k in ('medium_url','small_url','original_url') if safe_image(urls.get(k))),None)
 if not url:return None
 req=urllib.request.Request(url,headers={'User-Agent':'Comicore/1.0 (library cover metadata)','Accept':'image/*'})
 with comicvine.OPENER.open(req,timeout=12) as r:
  if not safe_image(r.geturl()) or not r.headers.get('Content-Type','').startswith('image/'):return None
  data=r.read(8*1024*1024+1)
 if len(data)>8*1024*1024:return None
 with Image.open(io.BytesIO(data)) as im:
  if im.width*im.height>25_000_000 or min(im.size)<80:return None
  im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((600,900));output=io.BytesIO();im.save(output,format='WEBP',quality=84)
 payload=output.getvalue();name=hashlib.sha256(payload).hexdigest()[:32]+'.webp';fd,tmp=tempfile.mkstemp(dir=DIR,prefix='.cover-')
 with os.fdopen(fd,'wb') as f:f.write(payload)
 os.replace(tmp,DIR/name)
 return {'cover':'/api/source-releases/cover/'+name,'source':'Comic Vine','issue_id':issue['id'],'volume_id':vid,'image_url':url}

class ListingCover(getcomics.Page):
 def __init__(self):super().__init__();self.images=[]
 def handle_starttag(self,tag,attrs):
  super().handle_starttag(tag,attrs);a=dict(attrs)
  if tag=='meta' and a.get('property')=='og:image' and a.get('content'):self.images.append(a['content'])

def safe_source_image(url):
 if not isinstance(url,str):return False
 u=urllib.parse.urlsplit(url)
 return u.scheme=='https' and u.netloc=='getcomics.org' and source_releases.safe_thumb(url)==url

def normalize_source_image(url):
 # Older listings advertise HTTP image URLs. Upgrade only the exact
 # first-party origin, validate the decoded safe image path, and never
 # issue an insecure request or follow an arbitrary redirect.
 if not isinstance(url,str):return None
 u=urllib.parse.urlsplit(url)
 if u.scheme=='http' and u.netloc=='getcomics.org':
  url=urllib.parse.urlunsplit(u._replace(scheme='https'))
 elif u.scheme=='https' and u.netloc in ('i0.wp.com','i1.wp.com','i2.wp.com'):
  # Verified WordPress image proxy: safe_thumb checks origin, path,
  # credentials and bounded resize parameters before mapping to origin.
  if source_releases.safe_thumb(url)!=url:return None
  url=urllib.parse.urlunsplit(('https','getcomics.org',u.path[len('/getcomics.org'):],'',''))
 return url if safe_source_image(url) else None

def source_cover(item):
 # Only exact release-page metadata and its OG cover; never follow a download link.
 with getcomics.LOCK:
  if getcomics.pause_until()>time.time():return None
  # Trusted thumbnail metadata from the exact feed/search listing saves
  # a redundant page request. Otherwise verify its exact heading and OG image.
  url=normalize_source_image(item.get('search_cover'))
  if not url:
   h=ListingCover();h.feed(getcomics.fetch(item['page']))
   title=' '.join(' '.join(h.h1).split())
   if item.get('kind','issue')=='issue':
    if not getcomics.title_match(title,item['title'],item['number'],item['year']):return None
   elif comicvine.norm(title)!=comicvine.norm(item['title']):return None
   url=next((v for a in h.images if (v:=normalize_source_image(a))),None)
  if not url:return None
  req=urllib.request.Request(url,headers={'User-Agent':'Comicore/1.0 (library cover metadata)','Accept':'image/*'})
  try:
   getcomics.reserve_request()
   with getcomics.OPENER.open(req,timeout=12) as r:
    if not safe_source_image(r.geturl()) or not r.headers.get('Content-Type','').startswith('image/'):return None
    data=r.read(8*1024*1024+1)
  except urllib.error.HTTPError as e:
   if e.code in (429,503):getcomics.record_pause(e)
   raise
 if len(data)>8*1024*1024:return None
 with Image.open(io.BytesIO(data)) as im:
  if im.width*im.height>25_000_000 or min(im.size)<80:return None
  im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((600,900));output=io.BytesIO();im.save(output,format='WEBP',quality=84)
 payload=output.getvalue();name=hashlib.sha256(payload).hexdigest()[:32]+'.webp';fd,tmp=tempfile.mkstemp(dir=DIR,prefix='.cover-')
 with os.fdopen(fd,'wb') as f:f.write(payload)
 os.replace(tmp,DIR/name)
 return {'cover':'/api/source-releases/cover/'+name,'source':'GetComics issue listing','image_url':url}

def cover_candidates(data,deferred,source_ready):
 # Browse defaults to unowned releases. Cover the same full bundle pool
 # returned to Discover, not a fixed slice dominated by owned titles.
 candidates=list(data.get('items',[])[:150])+list(data.get('extras',[]))
 eligible=[i for i in candidates if (not i.get('cover') or normalize_source_image(i.get('cover'))) and i['page'] not in deferred
           and (source_ready or i.get('kind','issue')=='issue')]
 def priority(i):
  missing=not bool(i.get('local'));bundle=i.get('kind')=='bundle'
  return (missing, bundle and i.get('bundle_ready') is not False, not bundle, i.get('listed',0),i['page'])
 return sorted(eligible,key=priority,reverse=True)

def loop(feed,resolve,source_window=lambda:True):
 # Clear only old negative cover lookups once for this normalization revision.
 # Successful persistent assets and provider-level pause remain untouched.
 with conn() as c:
  c.execute('CREATE TABLE IF NOT EXISTS discover_cover_version(id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL)')
  old=c.execute('SELECT version FROM discover_cover_version WHERE id=1').fetchone()
  if old is None or old[0]<2:
   c.execute('UPDATE discover_cover_fallback SET retry_at=0 WHERE value IS NULL')
   c.execute('INSERT OR REPLACE INTO discover_cover_version VALUES (1,2)')
 while True:
  try:
   now=int(time.time())
   with comicvine.connection() as c:used=c.execute('SELECT count(*) FROM calls WHERE at>?',(now-3600,)).fetchone()[0]
   cv_ready=comicvine.KEY.is_file() and not comicvine.cache_get('provider','pause') and not comicvine.cache_get('provider','auth-primary') and used<comicvine.BACKGROUND_LIMIT
   source_ready=source_window() and getcomics.pause_until()<=time.time()
   if not source_ready and not cv_ready:time.sleep(60);continue
   with conn() as c:
    deferred=set()
    for page,raw in c.execute('SELECT page,value FROM discover_cover_fallback WHERE retry_at>?',(now,)):
     if raw is None:deferred.add(page);continue
     try:
      v=json.loads(raw);name=pathlib.PurePosixPath(v.get('cover','')).name
      if name and (DIR/name).is_file():deferred.add(page)
     except (ValueError,TypeError,AttributeError):pass
   data=feed();items=cover_candidates(data,deferred,source_ready)
   item=items[0] if items else None
   if not item:time.sleep(60);continue
   value=None
   if source_ready:
    try:value=source_cover(item)
    except (getcomics.SourceError,urllib.error.HTTPError,OSError,ValueError,UnidentifiedImageError):pass
   if not value and cv_ready and item.get('kind','issue')=='issue':
    try:value=cover_for(item,resolve)
    except comicvine.Temporary:time.sleep(60);continue
    except (ValueError,UnidentifiedImageError,OSError,sqlite3.Error,TypeError,KeyError):pass
   remember(item['page'],value,30*86400 if value else 900)
   time.sleep(5)
  except Exception:time.sleep(60)
