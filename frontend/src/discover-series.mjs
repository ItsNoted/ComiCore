// Group presentation only. Keep exact selected source pages for adding/downloading.
const norm=x=>String(x||'').normalize('NFKC').toLowerCase().replace(/&/g,' and ').replace(/[^\p{L}\p{N}]/gu,'');
const pubkey=x=>{const k=norm(x);return ({marvelcomics:'marvel',dc:'dccomics',imagecomics:'image',idwpublishing:'idw',boomstudios:'boom',darkhorsecomics:'darkhorse'})[k]||k};
const exactKey=x=>Array.isArray(x.series_group)&&['volume','folder'].includes(x.series_group[0])?JSON.stringify(x.series_group):null;
function presentationKeys(items){
 const keys=new Map(),buckets=new Map();
 for(const x of items){
  const mapped=exactKey(x);if(mapped)keys.set(x.page,mapped);
  const title=norm(x.title),pub=pubkey(x.publisher);
  const year=Number(x.year);
  if(!title||!pub||!Number.isInteger(year)||!Number.isFinite(Number(x.number)))continue;
  const b=JSON.stringify([pub,title]);
  if(!buckets.has(b))buckets.set(b,[]);
  buckets.get(b).push(x);
 }
 for(const [bucket,rows] of buckets){
  const years=new Map();
  for(const x of rows){const y=Number(x.year);if(!years.has(y))years.set(y,[]);years.get(y).push(x)}
  const ordered=[...years.entries()].sort((a,b)=>a[0]-b[0]);let cluster=[],lastYear=0;
  const apply=()=>{
   if(!cluster.length)return;
   const verified=[...new Set(cluster.map(exactKey).filter(Boolean))];
   if(verified.length<=1){
    const k=verified[0]||JSON.stringify(['listed-title',bucket,Number(cluster[0].year)]);
    for(const x of cluster)if(!keys.has(x.page))keys.set(x.page,k);
   }else{
    // Multiple verified same-name volumes: never merge them or assign an
    // ambiguous listing to either. Group unresolved listings by release year.
    for(const x of cluster)if(!keys.has(x.page))keys.set(x.page,JSON.stringify(['unresolved-title',bucket,Number(x.year)]));
   }
  };
  for(const [y,rowsForYear] of ordered){
   // Adjacent calendar years can represent one numbered run only if the
   // issue numbering continues without resetting. Do not merge separate
   // reboots sharing a title across years, or arbitrarily bridge gaps.
   if(cluster.length){
    const prev=cluster.filter(i=>Number(i.year)===lastYear),priorMax=Math.max(...prev.map(x=>Number(x.number))),nextMin=Math.min(...rowsForYear.map(x=>Number(x.number)));
    const sameVerified=new Set([...cluster,...rowsForYear].map(exactKey).filter(Boolean));
    if(y!==lastYear+1||nextMin<=priorMax||nextMin>priorMax+1||sameVerified.size>1){apply();cluster=[]}
   }
   cluster.push(...rowsForYear);lastYear=y;
  }
  apply();
 }
 return keys;
}
export function groupDiscoverSeries(items,priority=()=>false){
 const singles=items.filter(x=>(x.kind||'issue')==='issue');
 const displayKeys=presentationKeys(singles),groups=new Map(),out=items.filter(x=>(x.kind||'issue')!=='issue');
 for(const x of singles){
  const key=displayKeys.get(x.page)||JSON.stringify(['release',x.page]);
  if(!groups.has(key))groups.set(key,[]);
  groups.get(key).push(x);
 }
 for(const [key,members] of groups){
  const newest=(a,b)=>(Number(b.year)||0)-(Number(a.year)||0)||(Number(b.number)||0)-(Number(a.number)||0)||(Number(b.listed)||0)-(Number(a.listed)||0)||Number(!!b.cover)-Number(!!a.cover);
  const newestIssue=[...members].sort(newest)[0];
  const latest=[...members].sort((a,b)=>Number(priority(b))-Number(priority(a))||newest(a,b))[0];
  const listed=new Set(members.map(x=>String(x.number))).size;
  const totals=members.map(x=>x.series_count).filter(c=>Number.isFinite(Number(c?.count))&&Number(c.count)>=listed);
  totals.sort((a,b)=>Number(a.estimated)-Number(b.estimated)||Number(b.count)-Number(a.count));
  out.push({...latest,series_card:true,series_latest:latest.page===newestIssue.page,series_group_key:key,series_listed_count:listed,series_count:totals[0]||null});
 }
 return out;
}
export function seriesAddLabel(x){
 if(Number(x.series_count?.count)>1||x.series_listed_count>1)return 'Add series';
 if(Number(x.series_count?.count)===1&&!x.series_count.estimated)return 'Add issue';
 return 'Add to library';
}
