import json,time,sqlite3
import server,source_releases,comicvine
server.ROOT.mkdir(exist_ok=True);server.init_coverage();server.make_index()
comicvine.KEY.write_text('synthetic-only-key')
page='https://getcomics.org/other-comics/fixture-ignition-5-2026/'
source_releases.CACHE.write_text(json.dumps({'updated':int(time.time()),'items':[{'title':'Fixture Ignition','number':'5','year':2026,'listed':int(time.time()),'page':page,'tags':['Other Comics','Ignition Press','Non 0-Day'],'kind':'issue'}]}))
folder=server.ROOT/'Ignition Press'/'Fixture Ignition';folder.mkdir(parents=True);source_releases.register(page,'Ignition Press','Fixture Ignition')
with sqlite3.connect(server.DB) as c:server.add_tracked_placeholders(c)
assert server.source_feed()['items'][0]['publisher']=='Ignition Press'
# No local issue exists; the exact source volume still hydrates all five catalog entries.
v={'id':12345,'name':'Fixture Ignition','publisher':{'name':'Ignition Press'},'start_year':2026,'count_of_issues':5}
server.resolve_release_volume=lambda i:{'id':v['id'],'title':v['name'],'publisher':'Ignition Press','start_year':2026,'volume':v,'count':5}
comicvine.cache_put('series-issues',str(v['id']),[{'id':i,'issue_number':str(i),'volume':{'id':v['id']},'cover_date':'2026-12-01','store_date':'2026-12-01','name':''} for i in range(1,6)],86400)
result=server.series_gap_result('Ignition Press','Fixture Ignition',[],prefer_live=True)
assert result['state']=='matched' and result['provider']=='Comic Vine' and result['catalog_total']==5 and len(result['missing'])==5,result
assert len(server.series_overview('Ignition Press','Fixture Ignition')['issues'])==5
# Remove exact mocked metadata to reproduce a provider-deferred source-only page.
with comicvine.connection() as c:c.execute("DELETE FROM cached WHERE kind='series-issues'")
with sqlite3.connect(source_releases.CHECKS) as c:c.execute("DELETE FROM release_metadata WHERE page=?",(page,))
with sqlite3.connect(server.COVERAGE_DB) as c:c.execute('INSERT OR REPLACE INTO page_lookup_retry VALUES (?,?,?)',('Ignition Press','Fixture Ignition',int(time.time())+3600))
r=server.series_overview('Ignition Press','Fixture Ignition')['metadata'];assert r.get('metadata_deferred') and not r.get('metadata_refreshing') and r['metadata_retry_at']>time.time(),r
print('PASS: fresh empty series resolves full issue list; deferred retry is not shown as pending; exact publisher mapping verified.')

# Existing summary cache lacks descriptions. One explicit summary request enriches
# the known volume without re-fetching the issue list or rendering provider HTML.
from unittest.mock import patch
comicvine.cache_put('volume-summary',str(v['id']),v,86400)
assert not comicvine.volume_synopsis_known(v)
synopsis=dict(v,description='<p>Fixture synopsis.</p><script>bad()</script>',deck='')
with patch.object(comicvine,'request',return_value={'results':[synopsis],'number_of_total_results':1}) as request:
 assert comicvine.refresh_known_volumes([v],require_synopsis=True)==[synopsis]
 assert request.call_count==1 and 'description' in request.call_args.args[1]['field_list']
assert comicvine.volume_synopsis(v)=='Fixture synopsis.'
assert comicvine.volume_synopsis(dict(v,description='  ',deck=''))=='Fixture synopsis.'
print('PASS: batched series synopsis hydration and safe text rendering.')
