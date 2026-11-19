import type {SourceProgress} from '@topomare/rockingest-core';

export type QueueSection='processing'|'ready_for_review'|'reviewed';

/** Pages that have finished processing at least once in this captured version. */
export function queuePages(progress:SourceProgress){
  const total=progress.verification.total??0;
  const completed=Math.min(total,progress.details?.fullyProcessedPages??progress.verification.completed);
  return {completed,total,percent:total?Math.floor(completed/total*100):0};
}

/** Reopened checks are separate from the page's completed processing milestone. */
export function recheckingPages(progress:SourceProgress){
  return Math.max(0,queuePages(progress).completed-progress.verification.completed);
}

export function hasBackgroundWork(progress:SourceProgress){
  return recheckingPages(progress)>0||Boolean(progress.followUp?.delivery.pending)
    ||Boolean(progress.followUp?.work.some(work=>work.pending>0))
    ||Boolean(progress.remaining?.some(work=>work.count>0));
}

/** Pages a person finished, out of those a person decided on or still has to. Automatic approvals count for neither. */
export function reviewedPages(progress:SourceProgress){
  const total=progress.facts.pagesReviewable??0;
  const completed=Math.min(total,progress.facts.pagesReviewed??0);
  return {completed,total,automatic:progress.facts.pagesAutomatic??0,percent:total?Math.floor(completed/total*100):0};
}

/** A source moves to Reviewed only once processing is finished and every one of its facts has a decision. */
export function queueSection(progress:SourceProgress):QueueSection{
  if(!progress.automatedComplete)return 'processing';
  // With proposal review on, a source waits for a person only while a climb proposal does.
  if(progress.proposals)return progress.proposals.awaiting>0?'ready_for_review':'reviewed';
  const {ready,awaitingVerification,reviewed}=progress.facts;
  return ready===0&&awaitingVerification===0&&reviewed>0?'reviewed':'ready_for_review';
}

/** Finished sources stay out of the way, unless a search or a problem means they need looking at. */
export function sectionStartsOpen(section:QueueSection,searching:boolean,problems:number){
  return section!=='reviewed'||searching||problems>0;
}

type Queued={sourceId:string;addedAt?:string|null;progress:SourceProgress};
const addedTime=(row:{addedAt?:string|null})=>row.addedAt?Date.parse(row.addedAt):Number.POSITIVE_INFINITY;

/** Sources finish one at a time, oldest first: the order Processing lists them in. */
export function processingOrder<T extends {parent:{addedAt?:string|null}}>(families:T[]){
  return [...families].sort((x,y)=>{
    const a=addedTime(x.parent),b=addedTime(y.parent);
    return a===b?0:a<b?-1:1;
  });
}

const STALLED_AFTER_MS=60*60*1000;

/** Whether any source has made progress recently. Without it, "queued" would hide a stall. */
export function queueMoving(rows:{progress:{lastProgressAt?:string|null}}[],now=Date.now()){
  return rows.some(row=>row.progress.lastProgressAt&&now-Date.parse(row.progress.lastProgressAt)<STALLED_AFTER_MS);
}

/** A source is taking its turn later when it has nothing running, is not first in line, and the queue is moving. */
export function waitingItsTurn(row:Queued,first:string|undefined,moving=true){
  return moving&&row.sourceId!==first&&!row.progress.details?.current.length;
}
