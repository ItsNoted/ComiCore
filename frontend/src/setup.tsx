import React,{useState,useEffect,useRef} from 'react';
import {Alert,Anchor,Button,Card,Center,Divider,Group,PasswordInput,Stack,Stepper,Text,TextInput,Title,Loader} from '@mantine/core';
import {KeyRound,ShieldCheck,Check,ExternalLink,LogOut,BookOpen} from 'lucide-react';
import {ComicoreWordmark} from './wordmark';
const CV='https://comicvine.gamespot.com/api/';
async function request(path,body?){const r=await fetch('/api/setup/'+path,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw Error(d.error||'Request failed');return d}
function Layout({children}){return <Center mih="100dvh" p="md" style={{background:'radial-gradient(ellipse at 100% 0%, #3b2715 0%, #191a1d 48%, #111213 100%)'}}><Card radius="md" withBorder w="min(100%, 650px)" p={{base:'lg',sm:'xl'}}><Stack gap="lg"><div style={{fontSize:25}}><ComicoreWordmark/></div>{children}</Stack></Card></Center>}
function KeyField({value,onChange}){return <Stack gap="xs"><PasswordInput label="Comic Vine API key" placeholder="Paste your API key" value={value} onChange={e=>onChange(e.currentTarget.value)} autoComplete="off"/><Anchor href={CV} target="_blank" rel="noopener noreferrer" size="sm">Get a Comic Vine API key <ExternalLink size={13}/></Anchor></Stack>}
export function SetupGate({children}){
 const [status,S]=useState(null),[step,Step]=useState(0),[pw,Pw]=useState(''),[confirm,C]=useState(''),[key,K]=useState(''),[busy,B]=useState(false),[error,E]=useState(''),[message,M]=useState(''),[user,U]=useState('admin');
 const loginPending=useRef(false);
 useEffect(()=>{request('status').then(S).catch(e=>E(e.message))},[]);
 async function run(fn){B(true);E('');try{await fn()}catch(e){E(e.message)}finally{B(false)}}
 const finish=(skip=false)=>run(async()=>{const s=await request('finish',{});if(skip)history.replaceState(null,'','/#settings');S(s)});
 if(!status)return <Layout>{error?<Alert color="red">{error}</Alert>:<Center><Loader color="gold"/></Center>}</Layout>;
 if(!status.enabled)return children;
 if(!status.authenticated)return <Layout><Stack component="form" gap="lg" onSubmit={e=>{e.preventDefault();if(loginPending.current)return;loginPending.current=true;void run(async()=>{S(await request('login',{username:user,password:pw}));Pw('')}).finally(()=>{loginPending.current=false})}}><Title order={3}>Sign in</Title><TextInput label="Username" name="username" autoComplete="username" value={user} onChange={e=>U(e.currentTarget.value)} required/><PasswordInput label="Password" name="password" value={pw} onChange={e=>Pw(e.currentTarget.value)} autoComplete="current-password" required/>{error&&<Alert color="red" role="alert">{error}</Alert>}<Button type="submit" loading={busy}>Sign in</Button></Stack></Layout>;
 if(status.complete)return children;
 return <Layout><Stack gap="xs"><Title order={2}>Set up Comicore</Title><Text c="dimmed" size="sm">Connect your metadata provider and secure your library.</Text></Stack><Stepper active={step} size="sm" allowNextStepsSelect={false} iconSize={30}>
  <Stepper.Step label="Password" icon={<ShieldCheck size={17}/>}>
   <Stack mt="lg" gap="sm"><Text fw={600}>{status.password_configured?'Password configured':'Set your admin password'}</Text>{!status.password_configured&&<><PasswordInput label="New password" placeholder="At least 8 characters" value={pw} onChange={e=>Pw(e.currentTarget.value)} autoComplete="new-password"/><PasswordInput label="Confirm password" value={confirm} onChange={e=>C(e.currentTarget.value)} autoComplete="new-password"/></>}<Group justify="space-between"><Button variant="subtle" color="gray" onClick={()=>Step(1)}>Skip</Button><Button loading={busy} onClick={()=>run(async()=>{if(!status.password_configured){if(pw!==confirm)throw Error('Passwords do not match.');S(await request('password',{password:pw}));Pw('');C('')}Step(1)})}>{status.password_configured?'Next':'Save & continue'}</Button></Group></Stack>
  </Stepper.Step>
  <Stepper.Step label="Comic Vine" icon={<KeyRound size={17}/>}>
   <Stack mt="lg" gap="md"><KeyField value={key} onChange={K}/><Text size="sm" c="dimmed">Optional. Used for series details and issue descriptions, not single-issue downloads.</Text>{message&&<Alert color={message==='Connected to Comic Vine.'?'teal':'yellow'}>{message}</Alert>}<Group justify="space-between"><Button variant="subtle" color="gray" onClick={()=>Step(2)}>Skip</Button><Button loading={busy} onClick={()=>run(async()=>{const s=await request('key',{key});K('');M(s.connected?'Connected to Comic Vine.':s.message);if(s.connected)Step(2)})}>Save & test</Button></Group></Stack>
  </Stepper.Step>
  <Stepper.Step label="Complete" icon={<Check size={17}/>}><Stack mt="lg"><Title order={3}>Ready to browse</Title><Button loading={busy} onClick={()=>finish(false)}>Open Comicore</Button></Stack></Stepper.Step>
 </Stepper>{error&&<Alert color="red">{error}</Alert>}<Divider/><Button color="gray" variant="subtle" onClick={()=>finish(true)} loading={busy}>Skip setup and go to Settings</Button></Layout>
}
export function SetupSettings(){
 const [status,S]=useState(null),[key,K]=useState(''),[pw,P]=useState(''),[current,C]=useState(''),[msg,M]=useState(''),[err,E]=useState(''),[busy,B]=useState(false);
 useEffect(()=>{request('status').then(S).catch(e=>E(e.message))},[]);
 if(!status?.enabled)return null;
 async function run(fn){B(true);M('');E('');try{await fn()}catch(e){E(e.message)}finally{B(false)}}
 return <Stack gap="md" mt="md"><Card withBorder padding="lg" radius="md"><Stack gap="sm"><Title order={4}>Comic Vine</Title><Text size="sm" c="dimmed">{status.cv_configured?'API key configured':'No API key configured'}</Text><KeyField value={key} onChange={K}/><Button w="fit-content" loading={busy} onClick={()=>run(async()=>{const s=await request('key',{key});K('');M(s.connected?'Connected to Comic Vine.':s.message);S(await request('status'))})}>Save & test</Button></Stack></Card><Card withBorder padding="lg" radius="md"><Stack gap="sm"><Title order={4}>Account</Title><Text size="sm" c="dimmed">Username: admin</Text>{status.password_configured&&<PasswordInput label="Current password" value={current} onChange={e=>C(e.currentTarget.value)} autoComplete="current-password"/>}<PasswordInput label="New password" value={pw} onChange={e=>P(e.currentTarget.value)} autoComplete="new-password"/><Group><Button loading={busy} onClick={()=>run(async()=>{S(await request('password',{password:pw,current}));P('');C('');M('Password saved.')})}>{status.password_configured?'Change password':'Set password'}</Button>{status.password_configured&&<Button variant="subtle" color="gray" leftSection={<LogOut size={16}/>} onClick={()=>run(async()=>{await request('logout',{});location.reload()})}>Sign out</Button>}</Group></Stack></Card>{msg&&<Alert>{msg}</Alert>}{err&&<Alert color="red">{err}</Alert>}</Stack>
}
