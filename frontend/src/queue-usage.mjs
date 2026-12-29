export function queueUsage(data){
 const capacity=Number(data?.capacity)||50;
 const used=Array.isArray(data?.jobs)?data.jobs.filter(j=>['queued','downloading','filing','paused','pausing'].includes(j.status)).length:Math.max(0,Number(data?.used)||0);
 return {used,capacity,tone:used>=capacity?'full':used>=capacity*.8?'near':'normal'};
}
