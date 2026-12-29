import React,{useEffect,useState,useRef} from 'react';
import {Alert,Anchor,Badge,Box,Button,Card,Divider,Group,Image,Modal,PasswordInput,Select,SegmentedControl,SimpleGrid,Stack,Switch,Text,TextInput,Title} from '@mantine/core';
import {CheckCircle,Download,Search,Server,BookOpen} from 'lucide-react';

async function req(path,body?) {
  const response=await fetch(path,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'Request failed');
  return data;
}
export function useNzbEnabled(){return false;}

export function NzbSettings(){
  const [data,D]=useState(null),[indexerKey,IK]=useState(''),[sabKey,SK]=useState(''),[message,M]=useState(''),[busy,B]=useState(false),[test,T]=useState(null);
  useEffect(()=>{req('/api/nzb/settings').then(D).catch(e=>M(e.message))},[]);
  if(!data)return null;
  const field=(k,v)=>D(old=>({...old,[k]:v}));
  async function save(check=false){
    B(true);M('');T(null);
    try{
      const next=await req('/api/nzb/settings',{enabled:data.enabled,indexer_url:data.indexer_url,sab_url:data.sab_url,category:data.category,indexer_key:indexerKey,sab_key:sabKey});
      D(next);IK('');SK('');
      if(check){const status=await req('/api/nzb/test',{});T(status);M('Connection test complete.')}
      else M('Settings saved.');
    }catch(e){M(e.message)}finally{B(false)}
  }
  return <Card mt="md" padding="md" withBorder radius="md">
    <Group justify="space-between" wrap="nowrap"><Group gap="sm"><Server size={20}/><Text fw={600}>NZB sources</Text></Group><Switch color="orange" checked={data.enabled} onChange={e=>field('enabled',e.currentTarget.checked)} aria-label="Enable NZB"/></Group>
    <Text c="dimmed" size="sm" mt="xs">Optional Newznab indexer and SABnzbd. GetComics remains available independently.</Text>
    <SimpleGrid cols={{base:1,sm:2}} mt="md" spacing="sm">
      <TextInput label="Indexer URL" value={data.indexer_url} onChange={e=>field('indexer_url',e.currentTarget.value)} placeholder="https://api.indexer.example"/>
      <PasswordInput label="Indexer API key" value={indexerKey} onChange={e=>IK(e.currentTarget.value)} placeholder={data.indexer_configured?'Saved — leave blank to keep':'Enter API key'}/>
      <TextInput label="SABnzbd URL" value={data.sab_url} onChange={e=>field('sab_url',e.currentTarget.value)} placeholder="http://sabnzbd:8080"/>
      <PasswordInput label="SABnzbd API key" value={sabKey} onChange={e=>SK(e.currentTarget.value)} placeholder={data.sab_configured?'Saved — leave blank to keep':'Enter API key'}/>
      <TextInput label="SAB category" value={data.category} onChange={e=>field('category',e.currentTarget.value)}/>
    </SimpleGrid>
    <Group justify="space-between" mt="md">
      <Group gap="xs"><Badge color={test?test.indexer?'teal':'red':data.indexer_configured?'gray':'gray'}>{test?test.indexer?'Indexer connected':'Indexer not confirmed':data.indexer_configured?'Indexer configured':'Indexer not configured'}</Badge><Badge color={test?test.sab?'teal':'red':'gray'}>{test?test.sab?'SAB connected':'SAB not confirmed':data.sab_configured?'SAB configured':'SAB not configured'}</Badge></Group>
      <Group gap="xs"><Button variant="light" color="orange" loading={busy} onClick={()=>save(true)}>Test connections</Button><Button color="orange" loading={busy} onClick={()=>save(false)}>Save</Button></Group>
    </Group>
    {message&&<Text size="sm" mt="sm" role="status">{message}</Text>}
  </Card>;
}

export function NzbPanel({target,onQueued}:{target?:{publisher:string,series:string,number:string},onQueued?:()=>void}){
  const [query,Q]=useState(target?target.series.replace(/\s*\(\d{4}.*\)$/,'')+' '+target.number:''),[data,D]=useState(null),[loading,L]=useState(false),[error,E]=useState(''),[selected,S]=useState(null),[publisher,P]=useState(''),[match,Match]=useState(''),[queued,Queued]=useState({}),[submitting,Submit]=useState(false),[resolving,Resolve]=useState(false),[suggestedSeries,Suggested]=useState(''),[view,V]=useState('missing');
  const selectionEpoch=useRef(0);
  async function load(offset=0,term=query){
    L(true);E('');
    try{
      const params=new URLSearchParams({q:term,offset:String(offset)});
      if(target){params.set('publisher',target.publisher);params.set('series',target.series);params.set('number',target.number)}
      D(await req('/api/nzb/search?'+params))
    }catch(e){E(e.message)}finally{L(false)}
  }
  useEffect(()=>{void load(0)},[]);
  function choose(x){
    const epoch=++selectionEpoch.current;S(x);E('');Suggested(x.suggested_series||x.title);Resolve(false);const matches=(x.matches||[]).filter(m=>!m.owned&&!m.queued);
    if(target){P(target.publisher);Match(JSON.stringify([target.publisher,target.series]));}
    else if(matches.length===1){P(matches[0].publisher);Match(JSON.stringify([matches[0].publisher,matches[0].series]));}
    else {P(x.publisher||'');Match(matches.length?'':'new');
      if(!matches.length&&!x.publisher){
        Resolve(true);
        req('/api/nzb/resolve?id='+encodeURIComponent(x.id)).then(meta=>{if(selectionEpoch.current===epoch&&meta.publisher){P(meta.publisher);Suggested(meta.series||x.title)}}).catch(()=>{}).finally(()=>{if(selectionEpoch.current===epoch)Resolve(false)});
      }
    }
  }
  async function queue(){
    if(!selected)return;
    const [p,s]=match==='new'?[publisher.trim(),suggestedSeries||selected.title]:match?JSON.parse(match):['',''];
    if(!p||!s)return;
    Submit(true);E('');
    try{
      const job=await req('/api/nzb/submit',{id:selected.id,publisher:p,series:s});
      Queued(prev=>({...prev,[selected.issue_key||selected.id]:job.id}));S(null);onQueued?.();
    }catch(e){E(e.message)}finally{Submit(false)}
  }
  const size=n=>n?((n/1024/1024).toFixed(1)+' MB'):'Size unknown';
  const state=x=>queued[x.issue_key||x.id]?'queued':x.blocked?'blocked':x.library_status||'available';
  const allItems=data?.items||[], visible=allItems.filter(x=>view==='all'||state(x)==='available');
  return <Stack gap="sm">
    <form onSubmit={e=>{e.preventDefault();void load(0)}}>
      <Group wrap="nowrap" align="end"><TextInput style={{flex:1}} value={query} onChange={e=>Q(e.currentTarget.value)} placeholder="Search comic releases" aria-label="Search NZB releases" leftSection={<Search size={17}/>}/><Button type="submit" color="orange" loading={loading}>Search</Button></Group>
    </form>
    <Group justify="space-between" wrap="wrap"><Text c="dimmed" size="xs">NZB indexer · {visible.length} matches</Text>{!target&&<SegmentedControl size="xs" value={view} onChange={V} data={[{label:"All issues",value:"all"},{label:"Not in library",value:"missing"}]}/>}</Group>
    {error&&!selected&&<Alert color="red">{error}</Alert>}
    {loading&&!data?<Text size="sm" c="dimmed">Searching indexer…</Text>:visible.length?<Stack gap={6}>{visible.map(x=><Card key={x.id} withBorder radius="sm" padding="xs">
      <Group wrap="nowrap" gap="sm">
        {x.cover?<Image src={x.cover} w={42} h={60} radius="sm" fit="cover" alt={x.title}/>:<Box w={42} h={60} style={{display:'grid',placeItems:'center',background:'var(--mantine-color-dark-6)',borderRadius:4,flexShrink:0}}><BookOpen size={20} opacity={.5}/></Box>}
        <Box style={{flex:1,minWidth:0}}><Text fw={600} size="sm" truncate>{x.title} #{x.number}</Text><Text c="dimmed" size="xs">{x.year} · {size(x.size)}{x.matches?.length===1?' · '+x.matches[0].publisher:x.publisher?' · '+x.publisher:''}</Text><Text c="dimmed" size="xs" lineClamp={1}>{x.release}</Text></Box>
        {state(x)==='blocked'?<Badge color="red" variant="light">Blocklisted</Badge>:state(x)==='owned'?<Badge color="teal" variant="light">In library</Badge>:state(x)==='queued'?<Badge color="orange" variant="light">Queued</Badge>:<Button size="xs" color="orange" variant="light" onClick={()=>choose(x)} aria-label={'Select '+x.title+' #'+x.number}><Download size={15}/></Button>}
      </Group>
    </Card>)}</Stack>:data?<Text c="dimmed" ta="center" py="lg">No matching unowned issues on this page. Try another search or page.</Text>:null}
    {data&&<Group justify="center"><Button size="xs" variant="default" disabled={loading||!data.offset} onClick={()=>load(Math.max(0,data.offset-60))}>Previous</Button><Text size="xs" c="dimmed">Page {Math.floor(data.offset/60)+1}</Text><Button size="xs" variant="default" disabled={loading||!data.more} onClick={()=>load(data.offset+60)}>Next</Button></Group>}
    <Modal opened={!!selected} onClose={()=>{selectionEpoch.current++;S(null)}} title={selected?selected.title+' #'+selected.number:''} centered size="md">
      {selected&&<Stack>
        <Text size="sm" c="dimmed">{selected.release}</Text>
        <Group><Badge>{selected.year}</Badge><Badge variant="outline">{size(selected.size)}</Badge></Group>
        <Select label="Library series" placeholder="Select destination" value={match||null} onChange={v=>Match(v||'')} data={[...(selected.matches||[]).map(m=>({value:JSON.stringify([m.publisher,m.series]),label:m.publisher+' / '+m.series+(m.owned?' · Owned':m.queued?' · Queued':''),disabled:!!(m.owned||m.queued)})),...(!target?[{value:'new',label:'Create a new series'}]:[])]} allowDeselect={false}/>
        {match==='new'&&(resolving?<Text size="sm" c="dimmed">Looking up publisher…</Text>:publisher?<Group justify="space-between"><Text size="sm">Publisher</Text><Badge color="orange" variant="light">{publisher}</Badge></Group>:<Select label="Publisher" placeholder="Choose publisher if metadata is unavailable" searchable data={['Marvel','DC Comics','Image Comics','Dynamite Entertainment','Dark Horse Comics','IDW Publishing','Titan Comics','BOOM! Studios','Mad Cave Studios','Rebellion','Oni Press','Archie Comics']} value={publisher||null} onChange={v=>P(v||'')}/>)}
        {error&&<Alert color="red">{error}</Alert>}
        <Button color="orange" leftSection={<Download size={16}/>} loading={submitting} disabled={resolving||!match||(match==='new'&&!publisher.trim())} onClick={queue}>Send to SABnzbd</Button>
      </Stack>}
    </Modal>
  </Stack>;
}
