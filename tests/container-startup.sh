#!/bin/sh
set -eu
image="${1:-ghcr.io/itsnoted/comicore:latest}"
cid=$(docker run -d --network none "$image")
trap 'docker rm -f "$cid" >/dev/null 2>&1 || true' EXIT
docker exec -i "$cid" python3 - <<'PY'
import json,time,urllib.request,urllib.error
base='http://127.0.0.1:8080'
def request(path,host='localhost:18872',origin=None,data=None):
    hdr={'Host':host}
    if data is not None:
        hdr.update({'Origin':origin,'Content-Type':'application/json'})
        data=json.dumps(data).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(base+path,data=data,headers=hdr),timeout=3) as r:
            return r.status,r.read()
    except urllib.error.HTTPError as e:return e.code,e.read()
for i in range(30):
    try:
        code,body=request('/api/setup/status')
        if code==200:break
    except OSError:pass
    time.sleep(1)
else:raise AssertionError('Startup failed')
assert not json.loads(body)['complete']
import sqlite3,pathlib
assert not pathlib.Path('/app/data/comicvine.key').exists()
with sqlite3.connect('file:/app/data/gcd-local-index.sqlite3?mode=ro',uri=True) as c:
    assert c.execute('select * from manifest').fetchone()==('2026-12-15',108546,660558)
assert request('/api/setup/status',host='wrong.example')[0]==403
assert request('/api/setup/finish',origin='http://wrong.example',data={})[0]==403
assert request('/api/setup/finish',origin='http://localhost:18872',data={})[0]==200
assert json.loads(request('/api/setup/status')[1])['complete']
assert request('/')[0]==200
print('PASS: actual one-container fresh launch, setup, rejected host/origin, UI served.')
PY
