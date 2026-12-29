// A Discover bundle is not a numbered issue. Retry by its verified
// release page, so the existing server code checks metadata and availability.
export function transferRetryKey(j){
 const t=j?.target;
 if(!t||j.blocklisted)return null;
 if(t.kind==='bundle'||t.kind==='collection')return typeof t.release_page==='string'&&t.release_page?JSON.stringify([t.kind,t.release_page]):null;
 return t.publisher&&t.series&&t.number!=null?JSON.stringify([t.publisher,t.series,t.number]):null;
}
export function retryRequest(j){
 const t=j?.target;
 if(!transferRetryKey(j))throw Error('No verified release to retry.');
 if(t.kind==='bundle'||t.kind==='collection')return ['/api/source-releases/download',{page:t.release_page}];
 return ['/api/downloads/getcomics',{publisher:t.publisher,series:t.series,number:t.number}];
}
export async function retryTransfers(items,post,onQueued=()=>{}){
 let queued=0,failed=0;const errors=[];
 for(const j of items){
  try{
   const result=await post(...retryRequest(j));
   if(result?.id||result?.queued){queued++;onQueued(result);}
   else throw Error(result?.message||result?.error||'The source did not queue this release.');
  }catch(e){
   failed++;const message=e?.message||'Retry failed';
   errors.push((j.filename||'Release')+': '+message);
   if(/queue is full/i.test(message))break;
  }
 }
 const remaining=items.length-queued-failed;
 return {queued,failed,remaining,notice:queued+' queued'+(failed?' · '+failed+' not queued':'')+(remaining?' · '+remaining+' not submitted':'')+(errors.length?' — '+errors.slice(0,3).join('; '):'')};
}
