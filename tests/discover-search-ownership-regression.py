"""Exercise exact ownership using a synthetic indexed library; no network."""
import ast,pathlib,sqlite3,sys,re
root=pathlib.Path(__file__).resolve().parent.parent/'backend'
if not (root/'server.py').is_file():root=pathlib.Path.cwd()
sys.path.insert(0,str(root))
import comicvine
tree=ast.parse((root/'server.py').read_text())
node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='mark_discover_issue_ownership')
c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
c.execute('create table comics(publisher,series,title,year)')
c.executemany('insert into comics values (?,?,?,?)',[
 ('Marvel','Synthetic v01 (2026)','Synthetic Issue 001 (2026)',2026),
 ('Marvel','Synthetic v1 (2026)','Synthetic Issue 003 (2026)',2026),
 ('Marvel','Synthetic (2012)','Synthetic Issue 002 (2012)',2012),
 ('Marvel','Synthetic v01 (2026)','Synthetic #4-5 (2026)',2026),
])
ns={'db':lambda:c,'comicvine':comicvine,'re':re}
exec(compile(ast.Module(body=[node],type_ignores=[]),'ownership','exec'),ns)
items=[{'page':str(n),'number':str(n)} for n in range(1,6)]
folders={str(n):{('Marvel','Synthetic v01 (2026)'),('Marvel','Synthetic v1 (2026)')} for n in range(1,6)}
ns['mark_discover_issue_ownership'](items,folders)
assert [i['issue_owned'] for i in items]==[True,False,True,False,False],items
print('PASS: exact issue, verified alias folders, distinct volumes, ranges do not imply ownership')
