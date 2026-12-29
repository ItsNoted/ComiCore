import React,{useEffect,useMemo,useState} from 'react';
import {Card,Image,AspectRatio,Text,Title,Group,Stack,Badge,Button,ActionIcon,TextInput,Select,SegmentedControl,SimpleGrid,Modal,Pagination,Skeleton,Loader,Alert,Tooltip,Box,Divider,Progress} from '@mantine/core';
import {Search,BookOpen,Download,Plus,ArrowUpRight,Library,CalendarDays,ImageOff} from 'lucide-react';
import './discover.css';
import {localizeProviderMessages} from './provider-time.mjs';
const date=(v)=>new Date(v*1000).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});
async function request(path,body?,signal?){const r=await fetch(path,body===undefined?{signal,cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=localizeProviderMessages(await r.json());if(!r.ok)throw Error(d.error||'Request failed');return d}
function Poster({item}){const [bad,B]=useState(false);useEffect(()=>B(false),[item.cover]);return <Box className="discover-poster-image"><AspectRatio ratio={2/3}>{item.cover&&!bad?<Image src={item.cover} alt={item.title+' #'+item.number+' cover'} loading="lazy" fit="cover" onError={()=>B(true)}/>:<Box className="discover-placeholder"><ImageOff size={30} strokeWidth={1.4}/><Text size="xs" c="dimmed">Cover unavailable</Text></Box>}</AspectRatio><Badge className="discover-issue" color="dark" variant="filled" size="sm">#{item.number}</Badge>{item.local&&<Badge className="discover-owned" color="teal" size="sm">In library</Badge>}</Box>}
export function Discover({goSeries,goRead}){
 const [data,D]=useState(null),[err,E]=useState(''),[query,Q]=useState(''),[pub,P]=useState(null),[view,V]=useState('missing'),[sort,S]=useState('newest'),[page,Page]=useState(1),[selected,SelectItem]=useState(null),[working,Working]=useState(''),[message,Message]=useState('');
 useEffect(()=>{const c=new AbortController();let gone=false;function load(){request('/api/source-releases',undefined,c.signal).then(x=>{if(!gone){D(x);E('')}}).catch(e=>{if(!gone&&e.name!=='AbortError')E(e.message)})}load();const t=setInterval(load,60000);return()=>{gone=true;c.abort();clearInterval(t)}},[]);
 const all=(data?.items||[]).filter(x=>/^\d+(?:\.\d+)?$/.test(String(x.number))&&!x.tags?.some(t=>['tpb','omnibus','fan-made','non-english'].includes(t.toLowerCase())));
 const pubs=[...new Set(all.map(x=>x.publisher).filter(Boolean))].sort();
 const items=useMemo(()=>all.filter(x=>(!pub||x.publisher===pub)&&(view==='all'||!x.local)&&(query.trim()===''||[x.title,x.publisher,'#'+x.number].some(v=>String(v||'').toLowerCase().includes(query.trim().toLowerCase())))).sort((a,b)=>sort==='oldest'?a.listed-b.listed:sort==='title'?a.title.localeCompare(b.title):b.listed-a.listed),[data,pub,view,query,sort]);
 const current=items.slice((page-1)*24,page*24);
 const [details,Details]=useState(null);
 const [transfers,Transfers]=useState({}),[viewer,Viewer]=useState(null);
 const job=selected?transfers[selected.page]:null;
 const transferring=!!job&&['queued','downloading','filing','lookup_queued','finding','paused','pausing'].includes(job.status);
 const filed=job?.status==='complete'&&job?.filed===true;
 const ready=viewer?.page===selected?.page&&viewer?.id;
 const percent=job?.total>0?Math.min(100,Math.round(100*job.received/job.total)):null;
 const mb=n=>((Number(n)||0)/1048576).toFixed(1)+' MB';
 const transferLabel=job?.status==='queued'?'Queued':job?.status==='downloading'?'Downloading':job?.status==='filing'?'Filing into library':filed?'Ready to read':job?.status==='complete'?'Downloaded — filing not complete':job?.status==='failed'?'Download failed':job?.status==='cancelled'?'Canceled':job?.status||'';
 useEffect(()=>{
  if(!selected?.page)return;
  const release=selected.page,c=new AbortController();let stopped=false,inflight=false,resolved=false;
  Viewer(null);
  async function poll(){
   if(stopped||inflight)return;inflight=true;
   try{
    const response=await request('/api/downloads',undefined,c.signal);
    if(stopped)return;
    const match=(response.jobs||[]).filter(j=>j.target?.release_page===release).sort((a,b)=>(b.created||0)-(a.created||0))[0];
    if(!match)return;
    Transfers(old=>({...old,[release]:match}));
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

 useEffect(()=>{Details(null);if(!selected?.page)return;const c=new AbortController();request('/api/source-releases/details?page='+encodeURIComponent(selected.page),undefined,c.signal).then(Details).catch(e=>{if(e.name!=='AbortError')Details({description:''})});return()=>c.abort()},[selected?.page]);

 useEffect(()=>Page(1),[pub,view,query,sort]);
 useEffect(()=>Page(n=>Math.min(n,Math.max(1,Math.ceil(items.length/24)))),[items.length]);
 const markAdded=(x,local)=>{D(old=>old?{...old,items:old.items.map(i=>i.page===x.page?{...i,local}:i)}:old);SelectItem(old=>old?.page===x.page?{...old,local}:old)};
 async function refreshLibrary(){try{D(await request('/api/source-releases'))}catch{}}

 const open=x=>{SelectItem(x);Message('')};
 async function add(x,openMore=false){
  if(x.local){if(openMore)goSeries(x.local.publisher,x.local.series);return x.local}
  Working(x.page);Message('');
  try{const r=await request('/api/source-releases/match-add',{page:x.page});const local={publisher:r.publisher,series:r.series,files:0};markAdded(x,local);Message('Series added to library.');void refreshLibrary();if(openMore)goSeries(local.publisher,local.series);return local}
  catch(e){Message(e.message);if(!selected)SelectItem(x);return null}finally{Working('')}
 }
 async function download(x){
  if(!data?.downloads_enabled){open(x);Message('Downloads are disabled.');return}
  open(x);Working(x.page);Message('Checking issue availability…');
  try{
   const result=await request('/api/source-releases/download',{page:x.page});
   if(result?.id){Transfers(old=>({...old,[x.page]:result}));Viewer(null)}
   if(result?.target?.publisher&&result?.target?.series){markAdded(x,{publisher:result.target.publisher,series:result.target.series,files:0});void refreshLibrary()}
   Message(result?.status==='complete'?'Issue filed.':result?.message||(result?.status==='queued'||result?.queued?'Issue queued. Check Downloads for status.':'Check Downloads for status.'));
  }catch(e){Message(e.message)}finally{Working('')}

 }
 return <main className="library-shell discover-shell">
  <Group justify="space-between" align="center" mb="lg" wrap="nowrap"><Title order={1} className="discover-heading">Discover</Title><Group gap="xs" wrap="nowrap"><Text size="xs" c="dimmed">{data?items.length+' single issues':''}</Text></Group></Group>
  <Group className="discover-toolbar" gap="sm" mb="lg" wrap="wrap">
   <TextInput className="discover-search" aria-label="Search releases" placeholder="Search releases" value={query} onChange={e=>Q(e.currentTarget.value)} leftSection={<Search size={17}/>}/>
   <Select className="discover-select" placeholder="All publishers" aria-label="Publisher" searchable clearable value={pub} data={pubs} onChange={P}/>
   <Select className="discover-sort" aria-label="Sort releases" value={sort} onChange={v=>S(v||'newest')} allowDeselect={false} data={[{label:'Newest first',value:'newest'},{label:'Oldest first',value:'oldest'},{label:'Title A–Z',value:'title'}]}/>
   <SegmentedControl value={view} onChange={V} data={[{label:'All issues',value:'all'},{label:'Not in library',value:'missing'}]} size="sm"/>
  </Group>
  {data?.updated>0&&<Group justify="space-between" mb="md" gap="xs"><Text size="xs" c="dimmed">GetComics · {data.preview?'Cached feed':'Updated'} {date(data.updated)}</Text></Group>}
  {err&&<Alert color="red" mb="md">{err}</Alert>}
  {!data?<SimpleGrid cols={{base:2,xs:3,md:4,lg:5,xl:6}} spacing="md">{Array.from({length:12},(_,i)=><Skeleton key={i} h={240}/>)}</SimpleGrid>:current.length?<SimpleGrid cols={{base:2,xs:3,md:4,lg:5,xl:6}} spacing={{base:'sm',md:'md'}}>{current.map(x=><Card key={x.page} padding="xs" radius="md" withBorder className="discover-poster-card">
   <Box component="button" onClick={()=>open(x)} aria-label={'Details for '+x.title+' #'+x.number} className="discover-poster-button"><Poster item={x}/></Box>
   <Text fw={650} size="sm" lineClamp={2} className="discover-title" mt={7} title={x.title}>{x.title}</Text>
   <Text size="xs" c="dimmed" truncate>{x.publisher||'Publisher unverified'}</Text><Text size="xs" c="dimmed" mt={3}>{date(x.listed)}</Text>
   <Group gap={5} mt="auto" pt={8} wrap="nowrap"><Button size="xs" variant={x.local?'light':'filled'} color="gold" className="discover-add" leftSection={x.local?<BookOpen size={14}/>:<Plus size={14}/>} loading={working===x.page} onClick={()=>x.local?goSeries(x.local.publisher,x.local.series):open(x)}>{x.local?'Series':'Add'}</Button><Tooltip label="Download this issue"><ActionIcon size="lg" variant="light" color="gold" aria-label={'Download '+x.title+' #'+x.number} onClick={()=>download(x)}><Download size={17}/></ActionIcon></Tooltip></Group>
  </Card>)}</SimpleGrid>:<Stack align="center" py="xl"><Library size={30} opacity={.45}/><Text c="dimmed">No matching single issues.</Text></Stack>}
  {items.length>24&&<Group justify="center" mt="xl"><Pagination value={page} total={Math.ceil(items.length/24)} onChange={n=>{Page(n);window.scrollTo(0,0)}} color="gold" size="sm"/></Group>}
  <Modal opened={!!selected} onClose={()=>SelectItem(null)} title={selected?.title} size="lg" centered radius="md" classNames={{body:'discover-modal-body'}}>{selected&&<Stack gap="md"><Box className="discover-modal-main"><Poster item={selected}/><Stack gap="sm"><Group gap={6}><Badge color="gold" variant="light">Issue #{selected.number}</Badge><Badge variant="outline" color="gray">{selected.year}</Badge></Group><Text size="sm" c="dimmed">{selected.publisher||'Publisher unverified'} · {date(selected.listed)}</Text>{details?.title&&<Text fw={600} size="sm">{details.title}</Text>}{details?.description?<Text size="sm" style={{whiteSpace:'pre-wrap'}}>{details.description}</Text>:details?<Text size="xs" c="dimmed">Issue synopsis unavailable.</Text>:<Group role="status" aria-live="polite" gap="xs" wrap="nowrap" bg="dark.6" px="sm" py={8} style={{borderRadius:8,minHeight:35}}><Loader size="xs" color="gold"/><Text c="dimmed" size="xs">Loading issue details…</Text></Group>}{selected.series_count?.count&&<Text size="sm">{selected.series_count.estimated?'At least ':''}{selected.series_count.count} issues in series</Text>}<Button color="gold" leftSection={selected.local?<BookOpen size={16}/>:<Plus size={16}/>} loading={working===selected.page} onClick={()=>selected.local?goSeries(selected.local.publisher,selected.local.series):add(selected,false)}>{selected.local?'Open series':'Add series'}</Button>{job&&<Box className="discover-transfer" p="sm" style={{background:'var(--mantine-color-dark-7)',border:'1px solid var(--mantine-color-dark-5)',borderRadius:8}}><Group justify="space-between" gap="xs"><Text size="sm" fw={600} c={filed?'teal.4':'gold.3'}>{ready?'Ready to read':filed?'Filed · locating issue':transferLabel}</Text>{percent!==null&&<Text size="xs" fw={700}>{filed?100:percent}%</Text>}</Group>{(transferring||filed)&&<><Progress mt={7} value={filed?100:percent??0} color={filed?'teal':'gold'} striped={transferring&&percent===null} animated={transferring&&percent===null} aria-label="Issue download progress"/>{job.received>0&&<Text size="xs" c="dimmed" mt={5}>{mb(job.received)}{job.total?' / '+mb(job.total):''}</Text>}</>}{job.error&&<Text size="xs" c="red.3" mt={5}>{job.error}</Text>}</Box>}{ready?<Button color="gold" leftSection={<BookOpen size={16}/>} onClick={()=>goRead(viewer.id)}>Open in viewer</Button>:<Button color="gold" variant="light" leftSection={<Download size={16}/>} loading={working===selected.page} disabled={transferring||filed} onClick={()=>download(selected)}>{transferring?'Download in progress':filed?'Finding filed issue…':'Download this issue'}</Button>}<Button color="gray" variant="default" leftSection={<Library size={16}/>} loading={working===selected.page} onClick={()=>add(selected,true)}>Browse more issues</Button><Button component="a" href={selected.page} target="_blank" rel="noopener noreferrer" variant="subtle" color="gray" rightSection={<ArrowUpRight size={14}/>}>View release listing</Button></Stack></Box>{message&&!job&&<Alert color={message.includes('added')?'teal':'gray'}>{message}</Alert>}</Stack>}</Modal>
 </main>
}
