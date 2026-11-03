import type {SourceProgress} from '@topomare/rockingest-core';

/** The one progress figure a queue row shows: pages with all automated work finished. */
export function queuePages(progress:SourceProgress){
  const total=progress.verification.total??0;
  const completed=Math.min(total,progress.details?.fullyProcessedPages??progress.verification.completed);
  return {completed,total,percent:total?Math.floor(completed/total*100):0};
}

/** Finished sources stay out of the way, unless a search or a problem means they need looking at. */
export function sectionStartsOpen(status:'ready_for_review'|'processing'|'approved',searching:boolean,problems:number){
  return status!=='approved'||searching||problems>0;
}
