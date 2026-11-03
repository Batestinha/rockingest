import type {SourceProgress} from '@topomare/rockingest-core';

export type QueueSection='processing'|'ready_for_review'|'reviewed';

/** The one progress figure a queue row shows: pages with all automated work finished. */
export function queuePages(progress:SourceProgress){
  const total=progress.verification.total??0;
  const completed=Math.min(total,progress.details?.fullyProcessedPages??progress.verification.completed);
  return {completed,total,percent:total?Math.floor(completed/total*100):0};
}

/** Pages whose every fact has a decision, out of the pages that have facts. */
export function reviewedPages(progress:SourceProgress){
  const total=progress.facts.pagesReviewable??0;
  const completed=Math.min(total,progress.facts.pagesReviewed??0);
  return {completed,total,percent:total?Math.floor(completed/total*100):0};
}

/** A source moves to Reviewed only once processing is finished and every one of its facts has a decision. */
export function queueSection(progress:SourceProgress):QueueSection{
  if(!progress.automatedComplete)return 'processing';
  const {ready,awaitingVerification,reviewed}=progress.facts;
  return ready===0&&awaitingVerification===0&&reviewed>0?'reviewed':'ready_for_review';
}

/** Finished sources stay out of the way, unless a search or a problem means they need looking at. */
export function sectionStartsOpen(section:QueueSection,searching:boolean,problems:number){
  return section!=='reviewed'||searching||problems>0;
}
