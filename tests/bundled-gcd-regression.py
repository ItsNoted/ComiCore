import pathlib,sys,tempfile,hashlib,threading,time,json,sqlite3
from unittest.mock import patch
sys.path.insert(0,'/usr/local/bin')
from comicore_gcd_seed import seed_gcd_index,DATABASE_SHA256,MANIFEST
# No shared host volume, no provider network.
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d);assert seed_gcd_index(p)
 index=p/'gcd-local-index.sqlite3'
 assert hashlib.sha256(index.read_bytes()).hexdigest()==DATABASE_SHA256
 before=index.stat().st_mtime_ns
 assert not seed_gcd_index(p) and index.stat().st_mtime_ns==before
 with sqlite3.connect('file:'+str(index)+'?mode=ro',uri=True) as c:
  assert c.execute('select * from manifest').fetchone()==MANIFEST
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d);custom=p/'gcd-local-index.sqlite3';custom.write_bytes(b'custom index fixture')
 assert not seed_gcd_index(p) and custom.read_bytes()==b'custom index fixture'
with tempfile.TemporaryDirectory() as d:
 p=pathlib.Path(d)
 try:seed_gcd_index(p,parts_dir=p);raise AssertionError('Missing bundled parts accepted')
 except RuntimeError:pass
 assert not (p/'gcd-local-index.sqlite3').exists()
seed_gcd_index(pathlib.Path('/app/data'))
threading.Thread.start=lambda _:None
import server,comicvine,source_releases,gcd_local
assert gcd_local.ready() and not comicvine.KEY.is_file()
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
item={'title':'Batman - Dark Detective #1 – 6 (2005)','kind':'bundle','number':'','year':2005,'page':'https://getcomics.org/dc/fixture-dark-detective-1-6-2005/','tags':[],'listed':int(time.time()),'publisher':'DC Comics'}
source_releases.CACHE.write_text(json.dumps({'items':[],'extras':[item],'updated':int(time.time())}))
with source_releases.check_conn() as c:
 c.execute('CREATE TABLE IF NOT EXISTS bundle_links(page TEXT PRIMARY KEY,state TEXT NOT NULL,expires INTEGER NOT NULL)')
 c.execute('INSERT INTO bundle_links VALUES (?,?,?)',(item['page'],'matched',int(time.time())+3600))
with patch.object(comicvine,'request',side_effect=AssertionError('Comic Vine forbidden')):
 data=server.source_feed({'items':[],'extras':[item],'updated':int(time.time())})
 assert len(data['extras'])==1 and data['extras'][0]['bundle_coverage']['missing']==6,data['extras']
 assert server.bundle_metadata_step() is False
print('PASS: bundled public GCD initializes clean persistent data without a key, preserves existing indexes and makes a verified bundle actionable without network.')
