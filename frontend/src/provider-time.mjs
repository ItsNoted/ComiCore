// Server publishes UTC instants. Format them in the browser's local timezone.
export function localizeProviderMessage(value,now=new Date()){
 if(typeof value!=='string'||!value.startsWith('GetComics'))return value;
 const m=value.match(/^(.*?(?:Retry-After until |retry after ))(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z|\d{1,2}:\d{2} [AP]M)\.?$/i);
 if(!m)return value;
 let date;
 if(m[2].includes('T'))date=new Date(m[2]);
 else{
  // Compatibility for running older UTC Docker containers; new builds send ISO UTC.
  const [,h,min,period]=m[2].match(/^(\d{1,2}):(\d{2}) ([AP]M)$/i);
  const hour=Number(h)%12+(period.toUpperCase()==='PM'?12:0);
  const base=Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate(),hour,Number(min));
  const closest=[base-86400000,base,base+86400000].sort((a,b)=>Math.abs(a-now.getTime())-Math.abs(b-now.getTime()))[0];
  date=new Date(closest);
 }
 if(!Number.isFinite(date.getTime()))return value;
 const clock=date.toLocaleTimeString(undefined,{hour:'numeric',minute:'2-digit'});
 const extra=date.toDateString()!==now.toDateString()?date.toLocaleDateString(undefined,{month:'short',day:'numeric'})+' ':'';
 return m[1]+extra+clock+'.';
}
export function localizeProviderMessages(value){
 if(!value||typeof value!=='object')return value;
 if(Array.isArray(value)){for(const item of value)localizeProviderMessages(item);return value}
 for(const [k,v] of Object.entries(value)){
  if(['message','error','waiting_reason'].includes(k)&&typeof v==='string')value[k]=localizeProviderMessage(v);
  else if(v&&typeof v==='object')localizeProviderMessages(v);
 }
 return value;
}
