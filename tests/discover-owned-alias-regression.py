import sqlite3,threading,contextlib
from unittest.mock import patch
threading.Thread.start=lambda self:None
import server
c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
c.execute('CREATE TABLE comics(id TEXT,publisher TEXT,series TEXT,title TEXT,year INTEGER,format TEXT)')
@contextlib.contextmanager
def db():yield c
pub='DC Comics';a='Fixture Detective v01 (2005)';b='Fixture Detective v1 (2005)'
for id,series,num in [('a',a,1),('b',b,2),('c',b,3)]:
 c.execute('INSERT INTO comics VALUES (?,?,?,?,?,?)',(id,pub,series,f'Fixture Detective Issue {num:03} (2005)',2005,'cbz'))
index={(2005,server.discover_publisher(pub),server.comicvine.title_key('Fixture Detective')):[{'publisher':pub,'series':a,'start_year':2005},{'publisher':pub,'series':b,'start_year':2005}]}
value={'id':1,'title':'Fixture Detective','publisher':pub,'start_year':2005}
spec={'numbers':['1','2','3'],'issue_years':{'1':'2005','2':'2005','3':'2005'}}
issues={n:{'2005'} for n in spec['numbers']}
token=server.DISCOVER_FOLDER_INDEX.set(index)
try:
 with patch.object(server,'db',db):
  plan=server.bundle_owned_plan(spec,[{'value':value,'numbers':spec['numbers']}],issues)
  assert plan['missing']==0 and plan['owned']==3 and plan['folder']['series']==b
  c.execute("DELETE FROM comics WHERE id='c'")
  assert server.bundle_owned_plan(spec,[{'value':value,'numbers':spec['numbers']}],issues) is None
finally:server.DISCOVER_FOLDER_INDEX.reset(token)
print('Fully owned equivalent aliases suppressed; partial ambiguous folders remain non-actionable.')
