export const ACTIVE_DOWNLOADS=['lookup_queued','finding','queued','downloading','filing','paused','pausing'];
const TRANSFER_STATES=ACTIVE_DOWNLOADS.filter(s=>s!=='lookup_queued'&&s!=='finding');
export function queueUsage(data){
 const capacity=Number(data?.capacity)||50;
 const used=Array.isArray(data?.jobs)?data.jobs.filter(j=>TRANSFER_STATES.includes(j.status)).length:Math.max(0,Number(data?.used)||0);
 const count=Array.isArray(data?.jobs)?data.jobs.filter(j=>ACTIVE_DOWNLOADS.includes(j.status)).length:Math.max(0,Number(data?.queue_count??used)||0);
 return {used,count,capacity,tone:used>=capacity?'full':used>=capacity*.8?'near':'normal'};
}
