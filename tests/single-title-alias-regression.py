import io,zipfile,time,json,pathlib,threading,sqlite3,xml.etree.ElementTree as E
from unittest.mock import patch
from PIL import Image
import server,downloads,source_releases
server.ROOT.mkdir(exist_ok=True);server.init_coverage()
marvel='Marvel';dc='DC Comics'
wade='Wade Wilson - Deadpool (2026)';sonic='DC x Sonic the Hedgehog - Metal Legion (2026)';old='DC x Sonic the Hedgehog – The Metal Legion'
for pub,series in [(marvel,wade),(dc,sonic),(dc,old)]: (server.ROOT/pub/series).mkdir(parents=True,exist_ok=True)
def archive(p,series,num,pub,year):
 r=E.Element('ComicInfo')
 for k,v in [('Series',series),('Number',num),('Publisher',pub),('Year',year)]:E.SubElement(r,k).text=str(v)
 image=io.BytesIO();Image.new('RGB',(180,250),'orange').save(image,'PNG')
 with zipfile.ZipFile(p,'w') as z:z.writestr('ComicInfo.xml',E.tostring(r));z.writestr('001.png',image.getvalue())
archive(server.ROOT/marvel/wade/'Fixture Issue 009 (2026).cbz','Wade Wilson: Deadpool','9','Marvel Comics',2026)
archive(server.ROOT/dc/sonic/'Fixture Issue 004 (2026).cbz','DC x Sonic the Hedgehog: Metal Legion','4','DC',2026)
server.make_index()
def fake_match(title,n,year,pubs):
 if year!=2026:return None
 if title=='Wade Wilson: Deadpool' and n in ('10','11') and pubs==['Marvel']:return dict(series_id=233270,title=title,publisher='Marvel',start_year=2026,number=n)
 if title=='DC x Sonic the Hedgehog: Metal Legion' and n=='1' and pubs==['DC Comics']:return dict(series_id=235839,title=title,publisher='DC Comics',start_year=2026,number=n)
 return None
def target(pub,series,num,year='2026'):return dict(publisher=pub,series=series,number=num,year=year)
def meta(series,num,pub,year='2026'):return dict(series=series,issue_number=num,publisher=pub,year=year)
p='https://getcomics.org/dc/fixture-metal-legion-1-2026/'
source_releases.register(p,dc,old)
source_releases.remember_search([dict(page=p,title=old,kind='issue',number='1',year=2026,listed=int(time.time()),tags=[])])
server.new_series.save_source_check(dc,old,'1',{'state':'matched','page':p},'Fixture Sonic.cbz')
with sqlite3.connect(server.DB) as c:server.add_source_placeholder(c,dc,old,p)
with patch.object(server.gcd_local,'release_match',side_effect=fake_match):
 for bad in [meta('Wade Wilson','9','Marvel Comics'),meta('Wade Wilson','10','DC'),meta('Wade Wilson','10','Marvel Comics','2025'),meta('Deadpool','10','Marvel Comics')]:
  assert server.single_alias_target(bad,target(marvel,wade,'10')) is None,bad
 assert server.single_alias_target(meta('Wade Wilson','10','Marvel Comics'),target(marvel,'Wade Wilson - Deadpool (2025)','10')) is None
 assert server.single_alias_target(meta('DC x Sonic the Hedgehog: Metal Legion','1','DC'),target(dc,old,'1'))['series']==sonic
 assert server.single_alias_folder(dc,old,'1','2026')['series']==sonic
 for n,pub,series,embedded,metadata_pub in [('10',marvel,wade,'Wade Wilson','Marvel Comics'),('11',marvel,wade,'Wade Wilson','Marvel Comics'),('1',dc,old,'DC x Sonic the Hedgehog: Metal Legion','DC')]:
  name=f'fixture-{pub}-{n}.cbz';src=downloads.OUT/name;archive(src,embedded,n,metadata_pub,2026)
  downloads.JOBS[n]=dict(id=n,filename=name,target=target(pub,series,n),status='complete',filed=False,error='Downloaded; unfiled: Embedded series does not match',created=time.time(),finished=time.time())
  assert server.held_single_step()
  assert downloads.JOBS[n]['filed'] and downloads.JOBS[n]['target']['series']==(wade if pub==marvel else sonic)
  assert not src.exists()
 assert source_releases.registrations()[p]==[dc,sonic] or tuple(source_releases.registrations()[p])==(dc,sonic)
 with server.db() as c:
  assert c.execute('select file_count from series_stats where publisher=? and series=?',(marvel,wade)).fetchone()[0]==3
  assert c.execute('select file_count from series_stats where publisher=? and series=?',(dc,sonic)).fetchone()[0]==2
  assert c.execute('select file_count from series_stats where publisher=? and series=?',(dc,old)).fetchone() is None
 assert not server.held_single_step()
 # Previously owned issue cannot be overwritten; archive remains staged.
 duplicate=downloads.OUT/'duplicate.cbz';archive(duplicate,'Wade Wilson','10','Marvel Comics',2026)
 try:server.file_download_result(duplicate,target(marvel,wade,'10'));raise AssertionError('duplicate overwritten')
 except ValueError as e:assert 'already present' in str(e)
 assert duplicate.is_file()
print('PASS: three held aliases automatically recover, canonical route and registration corrected; wrong number/year/publisher/title rejected, no duplicates.')
