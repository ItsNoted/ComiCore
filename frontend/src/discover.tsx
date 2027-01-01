import {SnapshotCatalog} from './snapshot-catalog';
import {compareDiscover,pendingMetadata} from './discover-order.mjs';
import {groupDiscoverSeries,seriesAddLabel} from './discover-series.mjs';
import React,{useEffect,useMemo,useState,useRef} from 'react';
import {Card,Image,AspectRatio,Text,Title,Group,Stack,Badge,Button,ActionIcon,TextInput,Select,SegmentedControl,SimpleGrid,Modal,Pagination,Skeleton,Loader,Alert,Tooltip,Box,Divider,Progress,Notification,Portal} from '@mantine/core';
import {Search,BookOpen,Download,Plus,ArrowUpRight,Library,CalendarDays,ImageOff,Check,Shuffle,X} from 'lucide-react';
import './discover.css';
import {NzbPanel,useNzbEnabled} from './nzb';
import {localizeProviderMessages} from './provider-time.mjs';
const kindOf=x=>x?.kind||'issue';const kindLabel=x=>kindOf(x)==='bundle'?'Bundle':kindOf(x)==='collection'?'Collection':'Issue';
const matchesSearch=(x,term,kind,pub,view,transfers,submitting,blocked)=> (kind==='all'||kindOf(x)===kind)&&(!pub||x.publisher===pub)&&(view==='all'||(term.length>=3&&kindOf(x)==='issue'?x.issue_owned!==true:!x.local)||activeTransfer(transfers[x.page])||submitting[x.page])&&(kindOf(x)!=='bundle'||!blocked.includes(String(x.page||'').replace(/\/+$/,'')))&&(!term||term.toLowerCase().split(/\s+/).every(t=>[x.title,x.publisher,'#'+x.number,String(x.year),...(x.tags||[])].join(' ').toLowerCase().includes(t)));
const activeTransfer=j=>!!j&&['queued','downloading','filing','lookup_queued','finding','paused','pausing'].includes(j.status);
const heldTransfer=j=>j?.status==='complete'&&!j.filed;
const transferPercent=j=>j?.total>0?Math.min(100,Math.round(100*(j.received||0)/j.total)):null;
const cardTransferLabel=j=>j?.status==='downloading'?'Downloading'+(transferPercent(j)!==null?' '+transferPercent(j)+'%':''):j?.status==='filing'?'Filing…':j?.status==='queued'?'Queued':j?.status==='paused'?'Paused':j?.status==='pausing'?'Pausing…':j?.status==='lookup_queued'||j?.status==='finding'?'Checking…':heldTransfer(j)?'Unfiled':j?.status==='failed'?'Failed':j?.status==='cancelled'?'Canceled':'';
const date=(v)=>new Date(v*1000).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});
async function request(path,body?,signal?){const r=await fetch(path,body===undefined?{signal,cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=localizeProviderMessages(await r.json());if(!r.ok)throw Error(d.error||'Request failed');return d}
function Poster({item}){const [bad,B]=useState(false);useEffect(()=>B(false),[item.cover]);return <Box className="discover-poster-image"><AspectRatio ratio={2/3}>{item.cover&&!bad?<Image src={item.cover} alt={item.title+(kindOf(item)==='issue'?' #'+item.number:'')+' cover'} loading="lazy" referrerPolicy="no-referrer" fit="cover" onLoad={e=>{const im=e.currentTarget;im.dataset.wide=String(im.naturalWidth>im.naturalHeight*1.15)}} onError={()=>B(true)}/>:<Box className="discover-placeholder"><ImageOff size={30} strokeWidth={1.4}/><Text size="xs" c="dimmed">Cover unavailable</Text></Box>}</AspectRatio><Badge className="discover-issue" color={kindOf(item)==='bundle'?'blue':kindOf(item)==='collection'?'violet':'dark'} variant="filled" size="sm">{kindOf(item)==='issue'?(item.series_card&&item.series_latest?'Latest #':'#')+item.number:kindLabel(item)}</Badge>{item.local&&<Badge className="discover-owned" color={kindOf(item)==='issue'&&item.issue_owned===false?'gray':'teal'} size="sm">{kindOf(item)==='issue'&&item.issue_owned===false?'Series in library':'In library'}</Badge>}</Box>}
function GetComicsDiscover({goSeries,goRead,intent}){
 const [data,D]=useState(null),[err,E]=useState(''),[query,Q]=useState(''),[pub,P]=useState(null),[view,V]=useState('missing'),[sort,S]=useState('newest'),[page,Page]=useState(1),[selected,SelectItem]=useState(null),[working,Working]=useState(''),[message,Message]=useState('');
 useEffect(()=>{const c=new AbortController();let gone=false,busy=false;async function load(){if(gone||busy||document.hidden)return;busy=true;try{const x=await request('/api/source-releases',undefined,c.signal);if(!gone){D(x);E('')}}catch(e){if(!gone&&e.name!=='AbortError')E(e.message)}finally{busy=false}}load();const t=setInterval(load,60000);return()=>{gone=true;c.abort();clearInterval(t)}},[]);
 const [kind,K]=useState('all'),[remote,Remote]=useState({q:'',items:[],next_page:null,pending_bundles:0,lookup_bundles:[]}),[searching,Searching]=useState(false),[searchMessage,SearchMessage]=useState('');
 const [bundleLookup,BundleLookup]=useState(''),[bundleLookupMessage,BundleLookupMessage]=useState({});
 const [transfers,Transfers]=useState({}),[viewer,Viewer]=useState(null),[submitting,Submitting]=useState({}),[cardMessage,CardMessage]=useState({});
 const [blocked,Blocked]=useState([]);
 const [randomPick,RandomPick]=useState(null),[randomBusy,RandomBusy]=useState(false),[randomError,RandomError]=useState('');
 const randomSeen=useRef<number[]>([]);
 async function shuffleDiscovery(){
  if(randomBusy)return;
  RandomBusy(true);RandomError('');
  try{
   const r=await request('/api/source-releases/random?exclude='+encodeURIComponent(randomSeen.current.join(',')));
   RandomPick(r.item||null);
   if(r.item)randomSeen.current=[...randomSeen.current,r.item.id].slice(-40);
   else RandomError(r.message||'No new catalog suggestions found.');
  }catch(e){RandomError(e.message)}finally{RandomBusy(false)}
 }
 function searchRandom(){
  if(!randomPick)return;
  if(randomPick.release){open(randomPick.release);RandomPick(null);RandomError('');return;}
  Q(randomPick.title);P(null);V('missing');K('all');S('newest');Page(1);RandomPick(null);RandomError('');
 }

 useEffect(()=>{if(!intent)return;const c=new AbortController();Q('');P(null);V('all');K('all');S('newest');Page(1);SelectItem(null);Message('');request('/api/source-releases',undefined,c.signal).then(fresh=>{D(fresh);if(intent.page){const exact=[...(fresh.items||[]),...(fresh.extras||[])].find(i=>i.page===intent.page);if(exact)SelectItem(exact);else E('This release is no longer in Discover.')}}).catch(e=>{if(e.name!=='AbortError')E(e.message)});return()=>c.abort()},[intent]);

 const [addError,AddError]=useState(null),[addToast,AddToast]=useState(null);
 const [adding,Adding]=useState({}),[cardAddErrors,CardAddErrors]=useState({});
 const addPending=useRef(new Set()),addErrorRef=useRef(null);
 useEffect(()=>{if(addError?.page!==selected?.page||!addError)return;const frame=requestAnimationFrame(()=>addErrorRef.current?.scrollIntoView({block:'nearest'}));return()=>cancelAnimationFrame(frame)},[addError,selected?.page]);
 useEffect(()=>{if(!addToast)return;const timer=setTimeout(()=>AddToast(null),1500);return()=>clearTimeout(timer)},[addToast]);
 const blockKey=page=>String(page||'').replace(/\/+$/,'');
 const pending=useRef(new Set());
 const term=query.trim();
 useEffect(()=>{if(kind!=='bundle'||term)return;const c=new AbortController();let busy=false;const t=setInterval(async()=>{if(busy||document.hidden)return;busy=true;try{D(await request('/api/source-releases',undefined,c.signal))}catch{}finally{busy=false}},15000);return()=>{c.abort();clearInterval(t)}},[kind,term]);
 useEffect(()=>{
  const c=new AbortController();let gone=false;
  Remote({q:term,items:[],next_page:null,pending_bundles:0,lookup_bundles:[]});SearchMessage('');Searching(false);
  if(term.length<3)return()=>c.abort();
  Searching(true);
  const timer=setTimeout(async()=>{
   const merged=new Map(),lookups=new Map();let next=1,pendingBundles=0;
   try{
    // The source limits each request and serializes provider calls. Continue
    // only when filtering leaves fewer than a page of usable results, for
    // at most two additional windows. Keep the manual cursor for deep search.
    for(let i=0;i<3&&next&&!gone;i++){
     const cursor=next;
     const r=await request('/api/source-releases/search?q='+encodeURIComponent(term)+(cursor===1?'':'&start='+cursor),undefined,c.signal);
     if(gone)return;
     for(const x of r.items||[])merged.set(x.page,x);
     pendingBundles+=r.pending_bundles||0;
     for(const x of r.lookup_bundles||[])lookups.set(x.page,x);
     next=r.next_page&&r.next_page>cursor?r.next_page:null;
     if(r.message)SearchMessage(r.message);
     Remote({q:term,items:[...merged.values()],next_page:next,pending_bundles:pendingBundles,lookup_bundles:[...lookups.values()]});
     if(r.state==='temporary'||groupDiscoverSeries([...merged.values()].filter(x=>matchesSearch(x,term,kind,pub,view,transfers,submitting,blocked))).length>=24)break;
    }
   }catch(e){if(!gone&&e.name!=='AbortError')SearchMessage(e.message)}
   finally{if(!gone)Searching(false)}
  },900);
  return()=>{gone=true;clearTimeout(timer);c.abort()}
 },[term,kind,view,pub]);
 async function moreSearch(){const next=remote.next_page;if(!next||searching)return;const q=term;Searching(true);try{const r=await request('/api/source-releases/search?q='+encodeURIComponent(q)+'&start='+next);Remote(old=>old.q===q?{q,items:[...old.items,...(r.items||[])],next_page:r.next_page||null,pending_bundles:(old.pending_bundles||0)+(r.pending_bundles||0),lookup_bundles:[...new Map([...(old.lookup_bundles||[]),...(r.lookup_bundles||[])].map(i=>[i.page,i])).values()]}:old);SearchMessage(r.message||'')}catch(e){SearchMessage(e.message)}finally{Searching(false)}}
 useEffect(()=>{if(!remote.pending_bundles||remote.q!==term||term.length<3)return;const c=new AbortController();const t=setInterval(()=>{request('/api/source-releases/search?q='+encodeURIComponent(term),undefined,c.signal).then(r=>Remote(old=>old.q===term?{...old,items:[...new Map([...old.items,...(r.items||[])].map(i=>[i.page,i])).values()],pending_bundles:r.pending_bundles||0,lookup_bundles:[...new Map([...(old.lookup_bundles||[]),...(r.lookup_bundles||[])].map(i=>[i.page,i])).values()]}:old)).catch(()=>{})},15000);return()=>{c.abort();clearInterval(t)}},[remote.pending_bundles,remote.q,term]);
 const local=[...(data?.items||[]).filter(x=>/^\d+(?:\.\d+)?$/.test(String(x.number))),...(data?.extras||[]).filter(x=>kindOf(x)==='bundle')];
 const merged=new Map((remote.q===term?remote.items:[]).map(x=>[x.page,x]));for(const x of local){const r=merged.get(x.page);merged.set(x.page,{...r,...x,cover:x.cover||r?.cover||null})}const all=[...merged.values()].filter(x=>kindOf(x)!=='bundle'||!blocked.includes(blockKey(x.page)));
 async function resolveBundle(x){
  if(bundleLookup)return;
  BundleLookup(x.page);BundleLookupMessage(m=>({...m,[x.page]:''}));const q=term;
  try{
   const r=await request('/api/source-releases/bundle-metadata',{page:x.page});
   if(r.item)Remote(old=>old.q===q?{...old,items:[...new Map([...old.items,r.item].map(i=>[i.page,i])).values()],lookup_bundles:(old.lookup_bundles||[]).filter(i=>i.page!==x.page)}:old);
   BundleLookupMessage(m=>({...m,[x.page]:r.message||''}));
  }catch(e){BundleLookupMessage(m=>({...m,[x.page]:e.message}))}finally{BundleLookup('')}
 }
 const lookupBundles=remote.q===term&&term.length>=3&&kind!=='issue'?(remote.lookup_bundles||[]).filter(x=>!all.some(i=>i.page===x.page)&&!blocked.includes(blockKey(x.page))):[];
 const pubs=[...new Set(all.map(x=>x.publisher).filter(Boolean))].sort();
 const items=useMemo(()=>{let filtered=all.filter(x=>matchesSearch(x,term,kind,pub,view,transfers,submitting,blocked));if(kind!=='bundle')filtered=groupDiscoverSeries(filtered,x=>activeTransfer(transfers[x.page])||heldTransfer(transfers[x.page])||!!submitting[x.page]);if(kind==='bundle'&&!term)filtered=filtered.sort((a,b)=>compareDiscover(a,b,'newest')).slice(0,50);return filtered.sort((a,b)=>compareDiscover(a,b,sort))},[data,remote,pub,view,query,sort,kind,transfers,submitting,blocked]);
 const visiblePageSize=kind==='bundle'&&!term?30:24;
 const current=items.slice((page-1)*visiblePageSize,page*visiblePageSize);
 useEffect(()=>{if(!selected?.page)return;const fresh=all.find(x=>x.page===selected.page);if(fresh)SelectItem(old=>old?.page===fresh.page?{...old,...fresh}:old)},[data,remote,selected?.page]);
 const [details,Details]=useState(null);
 const job=selected?transfers[selected.page]:null;
 const transferring=activeTransfer(job);
 const filed=job?.status==='complete'&&job?.filed===true;
 const ready=viewer?.page===selected?.page&&viewer?.id;
 const percent=transferPercent(job);
 const mb=n=>((Number(n)||0)/1048576).toFixed(1)+' MB';
 const transferLabel=job?.status==='queued'?'Queued':job?.status==='downloading'?'Downloading':job?.status==='filing'?'Filing into library':filed?'Ready to read':job?.status==='complete'?'Unfiled':job?.status==='failed'?'Download failed':job?.status==='cancelled'?'Canceled':job?.status||'';
 useEffect(()=>{
  if(!selected?.page)return;
  const release=selected.page,c=new AbortController();let stopped=false,inflight=false,resolved=false;
  Viewer(null);
  async function poll(){
   if(stopped||inflight)return;inflight=true;
   try{
    const response=await request('/api/source-releases/transfers?page='+encodeURIComponent(release),undefined,c.signal);
    if(stopped)return;
    const match=(response.jobs||[]).filter(j=>j.target?.release_page===release).sort((a,b)=>(b.created||0)-(a.created||0))[0];
    if(!match)return;
    Transfers(old=>({...old,[release]:match}));
    if(match.collection_id&&match.filed&&!resolved){resolved=true;Viewer({page:release,id:match.collection_id});void refreshLibrary();return}
    if(match.target?.kind==='bundle'){
     if(match.status==='complete'&&match.filed&&!resolved){resolved=true;markBundleFiled(match);void refreshLibrary()}
     return;
    }
    if(match.status==='complete'&&match.filed&&match.target?.publisher&&match.target?.series&&!resolved){
     const filename=String(match.filename||'').replace(/\.(cbz|cbr|cb7|cbt|pdf)$/i,'');
     if(!filename)return;
     const q=new URLSearchParams({publisher:match.target.publisher,series:match.target.series,q:'Issue '+String(match.target.number).padStart(3,'0')+' '+match.target.year,limit:'60'});
     const issues=await request('/api/comics?'+q.toString(),undefined,c.signal);
     if(stopped)return;
     const exact=(issues.items||[]).filter(i=>i.title===filename&&i.publisher===match.target.publisher&&i.series===match.target.series&&/^[a-f0-9]{32}$/.test(i.id));
     if(exact.length===1){resolved=true;Viewer({page:release,id:exact[0].id})}
    }
   }catch(e){if(e.name!=='AbortError'&&!stopped){/* retry on the next local poll */}}finally{inflight=false}
  }
  poll();const timer=setInterval(poll,1500);
  return()=>{stopped=true;c.abort();clearInterval(timer)};
 },[selected?.page]);

 useEffect(()=>{Details(null);if(!selected?.page||kindOf(selected)!=='issue')return;const c=new AbortController();request('/api/source-releases/details?page='+encodeURIComponent(selected.page),undefined,c.signal).then(Details).catch(e=>{if(e.name!=='AbortError')Details({description:''})});return()=>c.abort()},[selected?.page]);

 useEffect(()=>Page(1),[pub,view,query,sort,kind]);
 useEffect(()=>Page(n=>Math.min(n,Math.max(1,Math.ceil(items.length/visiblePageSize)))),[items.length]);
 const markAdded=(x,local)=>{D(old=>old?{...old,items:old.items.map(i=>i.page===x.page?{...i,local}:i)}:old);Remote(old=>({...old,items:old.items.map(i=>i.page===x.page?{...i,local}:i)}));SelectItem(old=>old?.page===x.page?{...old,local}:old)};
 function markBundleFiled(j){
  const t=j.target,run=t?.bundle_run,release=t?.release_page;
  if(!release||!run?.publisher||!run?.series||!j.filed)return;
  const total=run.numbers?.length||0;
  const local={publisher:run.publisher,series:run.series,files:total};
  const mark=x=>x.page===release?{...x,local,bundle_coverage:{owned:total,missing:0,total}}:x;
  D(old=>old?{...old,extras:(old.extras||[]).map(mark)}:old);
  Remote(old=>({...old,items:old.items.map(mark)}));
  SelectItem(old=>old?.page===release?mark(old):old);
 }
 async function refreshLibrary(){try{D(await request('/api/source-releases'))}catch{}}
 // Observe completed bundle transitions even after the modal closes. The
 // first snapshot is a baseline so historical jobs never hide deleted files.
 useEffect(()=>{
  const c=new AbortController();let stopped=false,busy=false,previous=null,timer=null,fast=false;
  async function sync(){
   if(stopped||busy||document.hidden)return;busy=true;
   try{
    const r=await request('/api/source-releases/transfers',undefined,c.signal);
    if(stopped)return;
    const blockedPages=[...new Set([...(Array.isArray(r.bundle_blocklist)?r.bundle_blocklist:[]),...(Array.isArray(r.dismissed_bundle_pages)?r.dismissed_bundle_pages:[])])];
    Blocked(old=>JSON.stringify(old)===JSON.stringify(blockedPages)?old:blockedPages);
    SelectItem(old=>old&&kindOf(old)==='bundle'&&blockedPages.includes(blockKey(old.page))?null:old);
    fast=(r.jobs||[]).some(activeTransfer);
    const latest={};
    for(const j of (r.jobs||[])){const page=j.target?.release_page;if(page&&(!latest[page]||(j.created||0)>(latest[page].created||0)))latest[page]=j}
    // Keep a freshly submitted job if a poll began just before its response.
    Transfers(old=>{
      const updated=Object.entries(latest).filter(([page,j]:any)=>{
        const was=old[page];return !was||(j.created||0)>=(was.created||0)&&['id','status','received','total','filed','error'].some(k=>j[k]!==was[k])
      });
      return updated.length?{...old,...Object.fromEntries(updated)}:old;
    });
    const jobs=Object.values(latest).filter((j:any)=>j.status==='complete'&&j.filed) as any[];
    const next=new Set(jobs.map(j=>j.id));
    if(previous){const changed=jobs.filter(j=>!previous.has(j.id));if(changed.length){
      changed.forEach(j=>j.target?.kind==='bundle'?markBundleFiled(j):j.target?.publisher&&j.target?.series&&markAdded({page:j.target.release_page},{publisher:j.target.publisher,series:j.target.series,files:1}));
      void refreshLibrary();
    }}
    previous=next;
   }catch{}finally{busy=false;if(!stopped)timer=setTimeout(sync,fast?1800:5000)}
  }
  function visible(){if(!document.hidden){clearTimeout(timer);if(!busy)void sync()}}
  document.addEventListener('visibilitychange',visible);sync();
  return()=>{stopped=true;c.abort();clearTimeout(timer);document.removeEventListener('visibilitychange',visible)};
 },[]);

 const open=x=>{SelectItem(x);Message('');AddError(null)};
 async function add(x,openMore=false,fromCard=false){
  if(x.local){if(openMore)goSeries(x.local.publisher,x.local.series);return x.local}
  if(addPending.current.has(x.page))return null;
  addPending.current.add(x.page);Adding(old=>({...old,[x.page]:true}));
  if(fromCard){CardAddErrors(old=>({...old,[x.page]:''}))}else{Working(x.page);Message('');AddError(null)};
  try{
   const r=await request('/api/source-releases/match-add',{page:x.page});
   if(!r?.added||!r.publisher||!r.series)throw Error(r?.error||'Series was not added.');
   const local={publisher:r.publisher,series:r.series,files:0};
   markAdded(x,local);void refreshLibrary();
   if(openMore){goSeries(local.publisher,local.series)}
   else{SelectItem(old=>old?.page===x.page?null:old);AddToast({page:x.page,at:Date.now()})}
   return local;
  }catch(e){if(fromCard)CardAddErrors(old=>({...old,[x.page]:e.message}));else AddError({page:x.page,text:e.message});return null}
  finally{addPending.current.delete(x.page);Adding(old=>({...old,[x.page]:false}));if(!fromCard)Working(old=>old===x.page?'':old)}
 }
 async function download(x,showDetails=true){
  if(pending.current.has(x.page)||activeTransfer(transfers[x.page])||heldTransfer(transfers[x.page]))return;
  const notice=m=>{if(showDetails)Message(m);else CardMessage(old=>({...old,[x.page]:m}))};
  if(!data?.downloads_enabled){if(showDetails)open(x);notice('Downloads are disabled.');return}
  if(showDetails){open(x);Working(x.page)}
  pending.current.add(x.page);Submitting(old=>({...old,[x.page]:true}));
  CardMessage(old=>({...old,[x.page]:''}));if(showDetails)Message('Checking issue availability…');
  try{
   const result=await request('/api/source-releases/download',{page:x.page});
   if(result?.id){
    Transfers(old=>({...old,[x.page]:result}));if(showDetails)Viewer(null);
    // Keep the Discover card visible while it is transferring, rather
    // than hiding it merely because a series placeholder was registered.
    if(showDetails&&kindOf(x)==='issue'&&result?.target?.publisher&&result?.target?.series){markAdded(x,{publisher:result.target.publisher,series:result.target.series,files:0});void refreshLibrary()}
    if(result.status&&!activeTransfer(result)&&!result.filed)notice(result.message||result.error||'Download unavailable.');else if(showDetails)Message(result.message||'Queued.');
   }else notice(result?.message||'Download unavailable.');
  }catch(e){notice(e.message)}finally{
   pending.current.delete(x.page);Submitting(old=>({...old,[x.page]:false}));if(showDetails)Working('')
  }
 }
 function cardActions(x){
  const j=transfers[x.page],active=activeTransfer(j),held=heldTransfer(j),busy=!!submitting[x.page],p=transferPercent(j),label=busy&&!active?'Checking…':cardTransferLabel(j),locked=active||busy||held;
  const isIssue=kindOf(x)==='issue';
  return <Box mt="auto" pt={8} className="discover-card-actions">
   <Group gap={5} wrap="nowrap">{!isIssue?
    <Button size="xs" variant="light" color={held?'orange':'gold'} fullWidth disabled={locked||(!x.local&&x.bundle_ready===false)} leftSection={x.local&&!locked?<BookOpen size={14}/>:<Download size={14}/>} onClick={()=>x.local?goSeries(x.local.publisher,x.local.series):download(x,false)}>{locked?label:x.local?'Open collection':x.bundle_ready===false?(['unavailable','incomplete'].includes(x.bundle_metadata_state)?'Metadata unavailable':x.bundle_metadata_state==='delayed'?'Retry scheduled':x.bundle_metadata_state==='checking'?'Checking metadata…':'Metadata pending'):'Download'}</Button>:
    <><Button size="xs" variant={x.local?'light':'filled'} color="gold" className="discover-add" leftSection={x.local?<BookOpen size={14}/>:<Plus size={14}/>} loading={!!adding[x.page]} onClick={()=>x.local?goSeries(x.local.publisher,x.local.series):add(x,false,true)}>{x.local?'Series':seriesAddLabel(x)}</Button><Tooltip label={locked?label:'Download this issue'}><ActionIcon size="lg" variant="light" color="gold" disabled={locked} aria-label={'Download '+x.title+' #'+x.number} onClick={()=>download(x,false)}>{busy&&!active?<Loader size="xs"/>:<Download size={17}/>}</ActionIcon></Tooltip></>}
   </Group>
   {cardAddErrors[x.page]&&!adding[x.page]&&!x.local&&<Text className="discover-card-message" size="xs" c="red.4" role="alert">{cardAddErrors[x.page]}</Text>}
   {(active||busy)&&<Box className="discover-card-progress" role="status" aria-live="polite">{isIssue&&<Text size="xs" c="gold.4" truncate>{label}</Text>}<Progress size={4} value={p??100} striped={p===null||j?.status==='filing'} animated={(p===null||j?.status==='filing')&&j?.status!=='paused'} color="gold" aria-label={'Download progress for '+x.title}/></Box>}
   {(held||['failed','unmatched','ambiguous','unavailable','temporary','interrupted'].includes(j?.status)||cardMessage[x.page])&&!active&&!busy&&<Text className="discover-card-message" size="xs" c="orange.4" title={cardMessage[x.page]||j?.error||label}>{cardMessage[x.page]||(held?'Unfiled · tap poster for details':j?.error||'Failed · tap to retry')}</Text>}
  </Box>
 }

 return <main className="library-shell discover-shell">
  <Group justify="space-between" align="center" mb="lg" wrap="nowrap"><Title order={1} className="discover-heading">Discover</Title><Group gap="xs" wrap="nowrap"><Text className="discover-count" size="xs" c="dimmed">{data?(kind==='bundle'&&!term?items.filter(x=>!pendingMetadata(x)).length+' ready · '+items.filter(pendingMetadata).length+' pending':items.length+(kind==='issue'?' series':' releases')):''}</Text><Button size="compact-sm" variant="light" color="gold" leftSection={<Shuffle size={15}/>} onClick={shuffleDiscovery} loading={randomBusy} aria-label="Shuffle unowned series">Shuffle</Button></Group></Group>
  <Group className="discover-toolbar" gap="sm" mb="lg" wrap="wrap">
   <TextInput className="discover-search" aria-label="Search releases" placeholder="Search GetComics" value={query} onChange={e=>Q(e.currentTarget.value)} leftSection={<Search size={17}/>} rightSection={searching?<Loader size="xs" color="gold"/>:null}/>
   <Select className="discover-select" placeholder="All publishers" aria-label="Publisher" searchable clearable value={pub} data={pubs} onChange={P}/>
   <Select className="discover-sort" aria-label="Sort releases" value={sort} onChange={v=>S(v||'newest')} allowDeselect={false} data={[{label:'Newest first',value:'newest'},{label:'Oldest first',value:'oldest'},{label:'Title A–Z',value:'title'}]}/>
   <Group className="discover-view-type-row" gap="xs" wrap="nowrap" align="center">
    <SegmentedControl value={view} onChange={V} data={[{label:'All releases',value:'all'},{label:'Not in library',value:'missing'}]} size="sm"/>
    <Select className="discover-type" size="sm" aria-label="Release type" allowDeselect={false} value={kind} onChange={v=>K(v||'all')} data={[{label:'All types',value:'all'},{label:'Single issues',value:'issue'},{label:'Bundles',value:'bundle'}]}/>
   </Group>
  </Group>
  {(randomPick||randomError)&&<Card className="discover-random-card" radius="md" withBorder p="sm" mb="lg"><Group wrap="nowrap" align="flex-start" justify="space-between" gap="sm"><Stack gap={4} style={{minWidth:0,flex:1}}><Group gap={6}><Badge color="gold" variant="light" leftSection={<Shuffle size={12}/>}>Random discovery</Badge><Text size="xs" c="dimmed">{randomPick?.release?'Cached release listing':'Local GCD catalog'}</Text></Group>{randomPick?<><Text fw={750} size="lg" style={{overflowWrap:'anywhere'}}>{randomPick.title}</Text><Text size="sm" c="dimmed">{randomPick.publisher} · {randomPick.start_year||'Year unknown'}{randomPick.end_year&&randomPick.end_year!==randomPick.start_year?'–'+randomPick.end_year:''}{randomPick.issue_count?' · '+randomPick.issue_count+' cataloged issues':''}</Text><Text size="xs" c="dimmed">{randomPick.release?'Not in your library. Direct archive link found; the file server may still refuse access.':'Not in your library. Release availability has not been checked.'}</Text><Button size="xs" color="gold" variant="light" leftSection={<Search size={14}/>} onClick={searchRandom} style={{alignSelf:'flex-start'}} >{randomPick.release?'View release':'Find releases'}</Button></>:<Text c="dimmed" size="sm" role="status">{randomError}</Text>}{randomPick&&randomError&&<Text c="orange.3" size="xs" role="alert">{randomError}</Text>}</Stack><ActionIcon variant="subtle" color="gray" aria-label="Dismiss random suggestion" onClick={()=>{RandomPick(null);RandomError('')}}><X size={16}/></ActionIcon></Group></Card>}
  {data?.updated>0&&<Group justify="space-between" mb="md" gap="xs"><Text size="xs" c="dimmed">{searching?'Searching GetComics…':term.length>=3?'GetComics search results':'GetComics · '+(data.preview?'Cached feed ':'Updated ')+date(data.updated)}</Text></Group>}{searchMessage&&<Text size="xs" c="dimmed" mb="sm">{searchMessage}</Text>}{remote.pending_bundles>0&&kind!=='issue'&&<Text size="xs" c="dimmed" mb="sm">Checking bundle direct links…</Text>}
  {err&&<Alert color="red" mb="md">{err}</Alert>}
  {!data?<SimpleGrid cols={{base:2,xs:3,md:4,lg:5,xl:6}} spacing="md">{Array.from({length:12},(_,i)=><Skeleton key={i} h={240}/>)}</SimpleGrid>:current.length?<SimpleGrid cols={{base:2,xs:3,md:4,lg:5,xl:6}} spacing={{base:'sm',md:'md'}}>{current.map(x=><Card key={x.series_group_key||x.page} padding="xs" radius="md" withBorder className={"discover-poster-card"+(kindOf(x)==='issue'?" discover-series-card":"")}>
   <Box component="button" onClick={()=>open(x)} aria-label={'Details for '+x.title+(kindOf(x)==='issue'?' #'+x.number:'')} className="discover-poster-button"><Poster item={x}/></Box>
   <Text fw={650} size="sm" lineClamp={2} className="discover-title" mt={7} title={x.title}>{x.title}</Text>
   <Text size="xs" c="dimmed" truncate>{x.publisher||'Publisher unverified'}</Text>{x.bundle_metadata_state==='source'&&<Text size="xs" c="gold.4">Source matched</Text>}{x.series_card&&<Text size="xs" c="gold.3" mt={3} title={x.series_count?.provider||'Verified release listings'}>{x.series_count?x.series_count.count+' '+(x.series_count.estimated?'known ':'')+'issues · ':''}{x.series_listed_count} listed</Text>}<Text size="xs" c="dimmed" mt={3}>{x.listing_date|| (x.listed?date(x.listed):x.year)}</Text>
   {cardActions(x)}
  </Card>)}</SimpleGrid>:<Stack align="center" py="xl"><Library size={30} opacity={.45}/><Text c="dimmed">{searching?'Searching GetComics…':'No matching releases.'}</Text></Stack>}
  {items.length>visiblePageSize&&<Group justify="center" mt="xl"><Pagination value={page} total={Math.ceil(items.length/visiblePageSize)} onChange={n=>{Page(n);window.scrollTo(0,0)}} color="gold" size="sm"/></Group>}
  {lookupBundles.length>0&&<Card mt="lg" withBorder radius="md" p="sm"><Stack gap="xs"><Text fw={600} size="sm">Optional metadata lookup</Text><Text size="xs" c="dimmed">These verified listings need a catalog match. Lookup uses Comic Vine only when requested.</Text>{lookupBundles.map(x=><Box key={x.page} py={5} style={{borderTop:'1px solid var(--mantine-color-dark-5)'}}><Group justify="space-between" align="center" gap="xs" wrap="nowrap"><Text size="sm" style={{minWidth:0,overflowWrap:'anywhere'}}>{x.title} ({x.year})</Text><Button size="compact-xs" variant="light" color="gold" loading={bundleLookup===x.page} disabled={!!bundleLookup&&bundleLookup!==x.page} onClick={()=>resolveBundle(x)}>Look up</Button></Group>{bundleLookupMessage[x.page]&&<Text size="xs" c="dimmed" mt={3}>{bundleLookupMessage[x.page]}</Text>}</Box>)}</Stack></Card>}
  {term.length>=3&&remote.q===term&&remote.next_page&&<Group justify="center" mt="md"><Button variant="subtle" color="gray" size="xs" loading={searching} onClick={moreSearch}>Search more source results</Button></Group>}
  <Modal opened={!!selected} onClose={()=>SelectItem(null)} title={selected?.title} size="lg" centered radius="md" classNames={{body:'discover-modal-body'}}>{selected&&(kindOf(selected)!=='issue'?<Box className="discover-modal-main"><Poster item={selected}/><Stack gap="sm"><Group><Badge color={kindOf(selected)==='bundle'?'blue':'violet'}>{kindLabel(selected)}</Badge><Badge variant="outline" color="gray">{selected.year}</Badge></Group><Text size="sm" c="dimmed">{selected.publisher||'Publisher unverified'} · {selected.listing_date||(selected.listed?date(selected.listed):selected.year)}</Text><Text size="sm">{kindOf(selected)==='bundle'?'Checks the library first and files missing issues into the matched series. Already-owned issues are skipped.':'Files the collected edition separately from numbered issues.'}</Text>{selected.bundle_metadata_state==='source'&&<Text size="xs" c="gold.4">Source matched · full catalog not verified</Text>}{selected.bundle_ready===false&&selected.bundle_metadata_message&&<Text size="xs" c="dimmed">{selected.bundle_metadata_message}</Text>}{selected.bundle_coverage&&<Group gap="xs"><Badge color="gray" variant="light">{selected.bundle_coverage.owned} already owned</Badge><Badge color="gold" variant="light">{selected.bundle_coverage.missing} missing of {selected.bundle_coverage.total}</Badge></Group>}{job&&<Box p="sm" style={{border:'1px solid var(--mantine-color-dark-5)',borderRadius:8}}><Group justify="space-between"><Text size="sm" fw={600}>{filed?(kindOf(selected)==='bundle'?'Bundle processed':'Ready to read'):transferLabel}</Text>{percent!==null&&<Text size="xs">{filed?100:percent}%</Text>}</Group>{(transferring||filed)&&<Progress mt={7} value={filed?100:percent??0} color={filed?'teal':'gold'} striped={transferring&&percent===null} animated={transferring&&percent===null}/>} {job.bundle_result&&<Group gap="xs" mt="sm">{['imported','duplicate','unmatched','invalid'].map(k=><Badge key={k} color={k==='imported'?'teal':k==='duplicate'?'gray':'orange'}>{job.bundle_result.counts[k]||0} {k==='duplicate'?'already owned':k}</Badge>)}</Group>}{job.error&&<Text size="xs" c="red.3" mt={5}>{job.error}</Text>}</Box>}{ready?<Button color="gold" leftSection={<BookOpen size={16}/>} onClick={()=>goRead(viewer.id)}>Open in viewer</Button>:selected.local?<Button color="gold" leftSection={<BookOpen size={16}/>} onClick={()=>goSeries(selected.local.publisher,selected.local.series)}>Open collection</Button>:<Button color="gold" leftSection={<Download size={16}/>} loading={working===selected.page||!!submitting[selected.page]} disabled={transferring||filed||heldTransfer(job)||selected.bundle_ready===false} onClick={()=>download(selected)}>{transferring?'Download in progress':filed?'Complete':selected.bundle_ready===false?(['unavailable','incomplete'].includes(selected.bundle_metadata_state)?'Metadata unavailable':selected.bundle_metadata_state==='delayed'?'Retry scheduled':selected.bundle_metadata_state==='checking'?'Checking metadata…':'Metadata pending'):'Download '+kindLabel(selected).toLowerCase()}</Button>}{message&&!job&&<Alert color="gray">{message}</Alert>}</Stack></Box>:<Stack gap="md"><Box className="discover-modal-main"><Poster item={selected}/><Stack gap="sm"><Group gap={6}><Badge color="gold" variant="light">Issue #{selected.number}</Badge><Badge variant="outline" color="gray">{selected.year}</Badge></Group><Text size="sm" c="dimmed">{selected.publisher||'Publisher unverified'} · {selected.listing_date||(selected.listed?date(selected.listed):selected.year)}</Text>{details?.title&&<Text fw={600} size="sm">{details.title}</Text>}{details?.description?<Text size="sm" style={{whiteSpace:'pre-wrap'}}>{details.description}</Text>:details?<Text size="xs" c="dimmed">Issue synopsis unavailable.</Text>:<Group role="status" aria-live="polite" gap="xs" wrap="nowrap" bg="dark.6" px="sm" py={8} style={{borderRadius:8,minHeight:35}}><Loader size="xs" color="gold"/><Text c="dimmed" size="xs">Loading issue details…</Text></Group>}{selected.series_identity&&<Text size="xs" c="dimmed">Series: {selected.series_identity.title} ({selected.series_identity.start_year})</Text>}{selected.series_count?.count&&<Text size="sm">{selected.series_count.count} {selected.series_count.estimated?'known issues in this title':'issues in verified series'}</Text>}<Button color="gold" leftSection={selected.local?<BookOpen size={16}/>:<Plus size={16}/>} loading={!!adding[selected.page]} onClick={()=>selected.local?goSeries(selected.local.publisher,selected.local.series):add(selected,false)}>{selected.local?'Open series':seriesAddLabel(selected)}</Button>{job&&<Box className="discover-transfer" p="sm" style={{background:'var(--mantine-color-dark-7)',border:'1px solid var(--mantine-color-dark-5)',borderRadius:8}}><Group justify="space-between" gap="xs"><Text size="sm" fw={600} c={filed?'teal.4':'gold.3'}>{ready?'Ready to read':filed?'Filed · locating issue':transferLabel}</Text>{percent!==null&&<Text size="xs" fw={700}>{filed?100:percent}%</Text>}</Group>{(transferring||filed)&&<><Progress mt={7} value={filed?100:percent??0} color={filed?'teal':'gold'} striped={transferring&&percent===null} animated={transferring&&percent===null} aria-label="Issue download progress"/>{job.received>0&&<Text size="xs" c="dimmed" mt={5}>{mb(job.received)}{job.total?' / '+mb(job.total):''}</Text>}</>}{job.error&&<Text size="xs" c="red.3" mt={5}>{job.error}</Text>}</Box>}{ready?<Button color="gold" leftSection={<BookOpen size={16}/>} onClick={()=>goRead(viewer.id)}>Open in viewer</Button>:<Button color="gold" variant="light" leftSection={<Download size={16}/>} loading={working===selected.page||!!submitting[selected.page]} disabled={transferring||filed||heldTransfer(job)} onClick={()=>download(selected)}>{transferring?'Download in progress':filed?'Finding filed issue…':'Download this issue'}</Button>}<Button color="gray" variant="default" leftSection={<Library size={16}/>} loading={!!adding[selected.page]} onClick={()=>add(selected,true)}>Browse more issues</Button><Button component="a" href={selected.page} target="_blank" rel="noopener noreferrer" variant="subtle" color="gray" rightSection={<ArrowUpRight size={14}/>}>View release listing</Button></Stack></Box>{message&&!job&&<Alert color={message.includes('added')?'teal':'gray'}>{message}</Alert>}{addError?.page===selected.page&&<Alert ref={addErrorRef} color="red" role="alert" title="Could not add series">{addError.text}</Alert>}</Stack>)}</Modal>
  {addToast&&<Portal><div className="discover-add-toast" role="status" aria-live="polite"><Notification color="teal" icon={<Check size={18}/>} withCloseButton={false} radius="md" shadow="md" title="Successfully added"/></div></Portal>}

 </main>
}

export function Discover({goSeries,goRead,intent}){
 const enabled=useNzbEnabled(),[source,S]=useState('getcomics');useEffect(()=>{if(intent)S('getcomics')},[intent]);
 return <><Group justify="flex-end" px="md" pt="sm"><SegmentedControl size="sm" color="orange" value={source} onChange={S} data={[{label:'Releases',value:'getcomics'},{label:'Local catalog',value:'catalog'},...(enabled?[{label:'NZB',value:'nzb'}]:[])]}/></Group>{source==='catalog'?<SnapshotCatalog goSeries={goSeries}/>:source==='nzb'&&enabled?<main className="library-shell discover-shell"><Title order={1} className="discover-heading" mb="md">Discover</Title><NzbPanel/></main>:<GetComicsDiscover goSeries={goSeries} goRead={goRead} intent={intent}/>}</>
}
