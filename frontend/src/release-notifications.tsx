import React,{useEffect,useState,useCallback} from 'react';
import {ActionIcon,Alert,Button,Divider,Group,Indicator,Popover,ScrollArea,Stack,Text,Title,Badge,Paper,Switch,Box,SimpleGrid,Loader} from '@mantine/core';
import {Inbox,BookOpen,Library,Check,ArrowUpRight} from 'lucide-react';
export async function releaseAlertRequest(path='',body?,signal?){
 const r=await fetch('/api/notifications'+path,body===undefined?{cache:'no-store',signal}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const d=await r.json();if(!r.ok)throw Error(d.error||'Notifications unavailable');return d;
}
export function useReleaseAlerts(){
 const [data,D]=useState(null);
 useEffect(()=>{let done=false,busy=false;const c=new AbortController();async function load(){if(done||busy||document.hidden)return;busy=true;try{const d=await releaseAlertRequest('',undefined,c.signal);if(!done)D(d)}catch(e){}finally{busy=false}}
 load();const t=setInterval(load,20000);document.addEventListener('visibilitychange',load);window.addEventListener('comicore-alert-settings',load);return()=>{done=true;c.abort();clearInterval(t);document.removeEventListener('visibilitychange',load);window.removeEventListener('comicore-alert-settings',load)}},[]);
 return {data,update:D};
}
export function ReleaseInbox({alerts,navigate,position='bottom-end'}){
 const [opened,O]=useState(false),[busy,B]=useState(false),[error,E]=useState('');
 const data=alerts.data,unread=data?.unread||0,enabled=data?.issue||data?.bundle;
 async function read(){B(true);E('');try{alerts.update(await releaseAlertRequest('/read',{}))}catch(e){E(e.message)}finally{B(false)}}
 return <Popover opened={opened} onChange={O} position={position} withinPortal shadow="md" radius="md" width={340} trapFocus><Popover.Target><ActionIcon variant="subtle" color="gray" size="lg" aria-label={'Notifications'+(unread?' ('+unread+' unread)':'')} title="Notifications" onClick={()=>O(x=>!x)}><Indicator color="orange" size={18} label={unread>99?'99+':unread} disabled={!unread} offset={1}><Inbox size={20} strokeWidth={1.8}/></Indicator></ActionIcon></Popover.Target><Popover.Dropdown className="comicore-release-inbox" p="sm"><Stack gap="sm"><Group justify="space-between" wrap="nowrap"><Title order={5}>Notifications</Title><Button size="compact-xs" variant="subtle" color="gray" leftSection={<Check size={14}/>} disabled={!unread} loading={busy} onClick={read}>Mark all read</Button></Group><Divider/>{error&&<Alert color="red">{error}</Alert>}{!data?<Loader size="sm" color="orange"/>:!data.items?.length?<Stack align="center" gap={7} py="lg"><Inbox size={28} strokeWidth={1.4} color="var(--mantine-color-dimmed)"/><Text size="sm" c="dimmed">{enabled?'No new releases yet':'Release alerts are off'}</Text>{!enabled&&<Button size="compact-xs" variant="subtle" onClick={()=>{O(false);navigate('settings')}}>Notification settings</Button>}</Stack>:<ScrollArea.Autosize mah={360} type="auto"><Stack gap={0}>{data.items.map(x=><Box key={x.id} py="xs" px={5} style={{borderBottom:'1px solid var(--mantine-color-dark-5)',background:x.seen?undefined:'rgba(230,116,34,.07)'}}><Group wrap="nowrap" align="flex-start" gap="xs"><Box mt={4}>{x.kind==='bundle'?<Library size={17}/>:<BookOpen size={17}/>}</Box><Box style={{minWidth:0,flex:1}}><Text fw={x.seen?500:650} size="sm" style={{overflowWrap:'anywhere'}}>{x.title}</Text><Group gap={6} mt={4}><Badge size="xs" color="orange" variant="light">{x.kind==='bundle'?'Bundle':'Issue'}</Badge><Text size="xs" c="dimmed">{new Date(x.detected*1000).toLocaleString([], {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})}</Text></Group></Box>{!x.seen&&<Box mt={8} w={7} h={7} bg="orange" style={{borderRadius:'50%',flexShrink:0}}/>}</Group></Box>)}</Stack></ScrollArea.Autosize>}<Button size="xs" variant="light" color="orange" rightSection={<ArrowUpRight size={14}/>} onClick={()=>{O(false);navigate('new-series')}}>Open Discover</Button></Stack></Popover.Dropdown></Popover>;
}
export function SettingsSwitchCard({label,description,checked,disabled,onChange}){
 return <Paper withBorder radius="md" p="md" className={'comicore-settings-switch'+(checked?' is-enabled':'')}><Group justify="space-between" wrap="nowrap" align="flex-start"><Stack gap={4} style={{minWidth:0}}><Text fw={650} size="sm">{label}</Text><Text size="xs" c="dimmed">{description}</Text></Stack><Switch aria-label={label} checked={!!checked} disabled={disabled} onChange={e=>onChange(e.currentTarget.checked)} color="orange" size="md" style={{flexShrink:0}}/></Group></Paper>;
}
export function ReleaseAlertSettings(){
 const [data,D]=useState(null),[busy,B]=useState(false),[error,E]=useState('');
 useEffect(()=>{const c=new AbortController();releaseAlertRequest('',undefined,c.signal).then(D).catch(e=>{if(e.name!=='AbortError')E(e.message)});return()=>c.abort()},[]);
 async function save(kind,enabled){B(true);E('');try{D(await releaseAlertRequest('/preferences',{kind,enabled}));window.dispatchEvent(new Event('comicore-alert-settings'))}catch(e){E(e.message)}finally{B(false)}}
 return <Stack gap="sm">{error&&<Alert color="red">{error}</Alert>}<SimpleGrid cols={{base:1,sm:2}} spacing="sm"><SettingsSwitchCard label="New single issues" description="Notify me when new single issues are discovered." checked={data?.issue} disabled={!data||busy} onChange={v=>save('issue',v)}/><SettingsSwitchCard label="New bundles" description="Notify me when new bundles are discovered." checked={data?.bundle} disabled={!data||busy} onChange={v=>save('bundle',v)}/></SimpleGrid></Stack>;
}
