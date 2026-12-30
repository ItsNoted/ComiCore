// Only releases explicitly waiting on metadata are demoted; ordinary
// single issues without a bundle readiness flag remain actionable.
export const pendingMetadata=item=>!item.local&&item.bundle_ready===false;
export function compareDiscover(a,b,sort='newest'){
 return Number(pendingMetadata(a))-Number(pendingMetadata(b))||
   (sort==='oldest'?a.listed-b.listed:sort==='title'?a.title.localeCompare(b.title):b.listed-a.listed);
}
