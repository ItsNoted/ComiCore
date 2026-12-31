import setup_auth,comicvine,tempfile,pathlib
class Handler:
    headers={}
    def j(self,d,status=200):return status,d
h=Handler()
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td)
    setup_auth.DATA=base;setup_auth.FILE=base/'setup.json'
    comicvine.KEY=base/'primary';comicvine.BACKUP_KEY=base/'discovery';comicvine.CACHE=base/'cache.sqlite3'
    seen=[]
    comicvine.request=lambda *a,**k:seen.append(comicvine.request_key())
    setup_auth.ENABLED=False
    for scope,p in [('primary',comicvine.KEY),('discovery',comicvine.BACKUP_KEY)]:
        assert setup_auth.action(h,'/api/setup/key',{'scope':scope,'key':'x'})[0]==422
        token='a'*30 if scope=='primary' else 'b'*30
        status,body=setup_auth.action(h,'/api/setup/key',{'scope':scope,'key':token})
        assert status==200 and body['connected'] and p.read_text()==token and p.stat().st_mode&0o777==0o600
        assert seen[-1]==(p,scope)
        assert token not in str(body) and token not in str(setup_auth.status(h))
    setup_auth.ENABLED=True
    setup_auth.save({'password_hash':'dummy'})
    assert setup_auth.action(h,'/api/setup/key',{'scope':'primary','key':'c'*30})[0]==401
    assert comicvine.KEY.read_text()=='a'*30
print('PASS key changes with and without optional authentication; correct scope and no credential leakage.')
