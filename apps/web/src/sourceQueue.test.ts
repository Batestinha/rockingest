import {describe,expect,it} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {processingHealth} from './SourceProcessing.js';
import {hasBackgroundWork,processingOrder,queueMoving,queuePages,queueSection,reviewedPages,recheckingPages,sectionStartsOpen,waitingItsTurn} from './sourceQueue.js';

const progress=(values:object)=>({verification:{completed:5,total:20},...values}) as unknown as SourceProgress;

describe('source queue row',()=>{
  it('prefers fully processed pages over pages merely checked',()=>{
    expect(queuePages(progress({details:{fullyProcessedPages:10}}))).toEqual({completed:10,total:20,percent:50});
    expect(queuePages(progress({}))).toEqual({completed:5,total:20,percent:25});
  });
  it('shows nothing rather than a false figure before the page count is known',()=>{
    expect(queuePages(progress({verification:{completed:0,total:null}}))).toEqual({completed:0,total:0,percent:0});
  });
  it('never reports more than the total when pages are reopened',()=>{
    expect(queuePages(progress({details:{fullyProcessedPages:25}})).percent).toBe(100);
  });
  it('retains processed pages while reporting rechecks separately',()=>{
    const p=progress({verification:{completed:2,total:664},details:{fullyProcessedPages:664}});
    expect(queuePages(p)).toEqual({completed:664,total:664,percent:100});
    expect(recheckingPages(p)).toBe(662);
    expect(hasBackgroundWork(p)).toBe(true);
  });
  it('never fills unfinished pages from source readiness or human review counts',()=>{
    const p=progress({automatedComplete:true,verification:{completed:1,total:4},details:{fullyProcessedPages:3},facts:{pagesReviewed:4}});
    expect(queuePages(p)).toEqual({completed:3,total:4,percent:75});
    expect(recheckingPages(p)).toBe(2);
    expect(processingHealth(p).text).not.toBe('Processing complete');
    expect(recheckingPages(progress({details:{fullyProcessedPages:3}}))).toBe(0);
  });
});

describe('source queue sections',()=>{
  it('collapses finished sources unless a search or problem needs them',()=>{
    expect(sectionStartsOpen('ready_for_review',false,0)).toBe(true);
    expect(sectionStartsOpen('processing',false,0)).toBe(true);
    expect(sectionStartsOpen('reviewed',false,0)).toBe(false);
    expect(sectionStartsOpen('reviewed',true,0)).toBe(true);
    expect(sectionStartsOpen('reviewed',false,1)).toBe(true);
  });
});

describe('source queue placement',()=>{
  const placed=(automatedComplete:boolean,ready:number,awaitingVerification:number,reviewed:number)=>queueSection({automatedComplete,facts:{ready,awaitingVerification,reviewed}} as unknown as SourceProgress);
  it('keeps a source in Processing until automated work finishes, even with facts to review or decided',()=>{
    expect(placed(false,5,0,0)).toBe('processing');
    expect(placed(false,0,0,9)).toBe('processing');
  });
  it('only moves a source to Reviewed when every fact has a decision',()=>{
    expect(placed(true,1,0,99)).toBe('ready_for_review');
    expect(placed(true,0,1,99)).toBe('ready_for_review');
    expect(placed(true,0,0,0)).toBe('ready_for_review');
    expect(placed(true,0,0,99)).toBe('reviewed');
  });
  it('with proposal review on, waits for a person only while a climb proposal does',()=>{
    const proposals=(awaiting:number,complete=true)=>queueSection({automatedComplete:complete,facts:{ready:7,awaitingVerification:0,reviewed:0},
      proposals:{awaiting}} as unknown as SourceProgress);
    expect(proposals(2)).toBe('ready_for_review');
    expect(proposals(0)).toBe('reviewed');
    expect(proposals(3,false)).toBe('processing');
  });
  it('counts reviewed pages only among pages with facts',()=>{
    expect(reviewedPages({facts:{pagesReviewable:20,pagesReviewed:5}} as unknown as SourceProgress)).toEqual({completed:5,total:20,automatic:0,percent:25});
    expect(reviewedPages({facts:{pagesReviewable:11,pagesReviewed:0,pagesAutomatic:15}} as unknown as SourceProgress)).toEqual({completed:0,total:11,automatic:15,percent:0});
    expect(reviewedPages({facts:{}} as unknown as SourceProgress).total).toBe(0);
  });
  it('lists processing sources oldest first, unknown dates last',()=>{
    const family=(addedAt:string|null)=>({parent:{addedAt}});
    expect(processingOrder([family(null),family('2026-11-03T00:00:00Z'),family(null),family('2026-11-01T00:00:00Z')]).map(item=>item.parent.addedAt))
      .toEqual(['2026-11-01T00:00:00Z','2026-11-03T00:00:00Z',null,null]);
  });
  it('treats a source as queued only when it is idle and not first in line',()=>{
    const row=(sourceId:string,current:string[])=>({sourceId,progress:{details:{current}} as unknown as SourceProgress});
    expect(waitingItsTurn(row('b',[]),'a')).toBe(true);
    expect(waitingItsTurn(row('a',[]),'a')).toBe(false);
    expect(waitingItsTurn(row('b',['running']),'a')).toBe(false);
  });
  it('stops calling sources queued once nothing in the queue has moved for an hour',()=>{
    const now=Date.parse('2026-11-03T12:00:00Z');
    const at=(lastProgressAt:string|null)=>({progress:{lastProgressAt}});
    expect(queueMoving([at('2026-11-03T08:00:00Z'),at('2026-11-03T11:30:00Z')],now)).toBe(true);
    expect(queueMoving([at('2026-11-03T08:00:00Z'),at(null)],now)).toBe(false);
    const row={sourceId:'b',progress:{details:{current:[]}} as unknown as SourceProgress};
    expect(waitingItsTurn(row,'a',true)).toBe(true);
    expect(waitingItsTurn(row,'a',false)).toBe(false);
  });
});
