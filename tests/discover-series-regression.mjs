import assert from 'node:assert/strict';
import {groupDiscoverSeries,seriesAddLabel} from '../frontend/src/discover-series.mjs';
// A continuous numbered run crosses a release-year boundary; only two of
// ten listings have catalog identities. No live provider is necessary.
const title='Fixture Infernal Hero',publisher='Fixture Press',key=['volume','fixturepress','fixtureinfernalhero',2026];
const fixture=(page,title,n,year,pub,group,count=null)=>({page,title,number:String(n),year,publisher:pub,series_group:group,series_count:count,kind:'issue',listed:n});
const items=Array.from({length:10},(_,i)=>fixture('f'+i,title,i+1,i<2?2025:2026,publisher,i>=8?key:['release','f'+i],i>=8?{count:10,estimated:false}:null));
for(const sub of ['Avengers','Spider-Man','Fantastic Four','Wolverine'])items.push(fixture('vs'+sub,title+' vs. '+sub,1,2026,publisher));
const grouped=groupDiscoverSeries(items);
assert.equal(grouped.length,5);const main=grouped.filter(x=>x.title===title);
assert.equal(main.length,1);assert.equal(main[0].number,'10');assert.equal(main[0].series_listed_count,10);assert.equal(main[0].series_count.count,10);assert.equal(seriesAddLabel(main[0]),'Add series');
assert.equal(grouped.filter(x=>x.title.startsWith(title+' vs.')).length,4);
const t='Fixture',dc='DC Comics';
const inputs=[fixture('a',t,1,2024,dc,['volume','dc','fixture',2024]),fixture('b',t,2,2024,dc),fixture('c',t,1,2025,dc,['volume','dc','fixture',2025]),fixture('d',t,2,2025,dc),fixture('e',t,1,2024,'Marvel'),fixture('f',t,2,2024,'Marvel'),fixture('g',t,1,2010,dc),fixture('h',t,2,2020,dc),fixture('i','Different',1,2024,dc),fixture('j','Different',2,2024,dc)];
const out=groupDiscoverSeries(inputs);assert.equal(out.length,6);assert.equal(out.find(x=>x.page==='b').series_listed_count,2);assert.equal(out.find(x=>x.page==='d').series_listed_count,2);assert.equal(out.find(x=>x.page==='f').publisher,'Marvel');
const single=fixture('s','One Shot',1,2026,publisher,['volume','fixturepress','oneshot',2026],{count:1,estimated:false});
assert.equal(seriesAddLabel(groupDiscoverSeries([single])[0]),'Add issue');assert.equal(seriesAddLabel(groupDiscoverSeries([fixture('u','Unknown',1,2026,publisher)])[0]),'Add to library');
assert.equal(groupDiscoverSeries(items,x=>x.page==='f0').find(x=>x.title===title).page,'f0');
assert.equal(groupDiscoverSeries(items,x=>x.page==='f0').find(x=>x.title===title).series_latest,false);
console.log('PASS: mixed cached/unresolved continuous ten-issue run groups to latest; distinct crossovers, reboots, publisher/year gaps, Add labels and active rendering preserved.');
