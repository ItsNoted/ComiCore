/** Estimate current transfer speed from rolling server byte counters.
 * A new transfer starts with no rate; never fabricate a speed for an idle job.
 */
export function sampleDownloadSpeeds(jobs, samples, now=performance.now()) {
  const active=new Set();
  const result=jobs.map(job=>{
    if(job.status!=='downloading')return {...job,speed:null};
    active.add(job.id);
    const received=Number(job.received)||0;
    let points=samples.get(job.id)||[];
    if(points.length&&received<points[points.length-1].received)points=[];
    points=points.filter(p=>now-p.time<=6000);
    if(!points.length||now>points[points.length-1].time)points.push({time:now,received});
    samples.set(job.id,points);
    const first=points[0],elapsed=(now-first.time)/1000;
    const speed=elapsed>=0.7?Math.max(0,(received-first.received)/elapsed):null;
    return {...job,speed};
  });
  for(const id of samples.keys())if(!active.has(id))samples.delete(id);
  return result;
}
export function speedLabel(rate){
  if(rate==null)return 'Measuring…';
  return rate>=1048576?(rate/1048576).toFixed(1)+' MB/s':(rate/1024).toFixed(rate<10240?1:0)+' KB/s';
}

// SAB reports a number of waiting slots as Downloading. Keep the spotlight
// on one current NZB transfer, and keep the rest in the compact queue.
export function partitionTransfers(active) {
  const candidates=active.filter(j=>j.source==='nzb'&&j.status==='downloading');
  const current=candidates.find(j=>Number(j.speed)>0)
    || candidates.find(j=>Number(j.received)>0)
    || candidates[0];
  const transferring=active.filter(j=>j.source==='nzb'?j.id===current?.id:['downloading','filing'].includes(j.status));
  const ids=new Set(transferring.map(j=>j.id));
  const waiting=active.filter(j=>!ids.has(j.id)).map(j=>
    j.source==='nzb'&&j.status==='downloading'&&!(Number(j.speed)>0)
      ?{...j,status:'queued'}:j);
  return {transferring,waiting};
}
