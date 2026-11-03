import {describe,expect,it} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {queuePages,sectionStartsOpen} from './sourceQueue.js';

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
});

describe('source queue sections',()=>{
  it('collapses finished sources unless a search or problem needs them',()=>{
    expect(sectionStartsOpen('ready_for_review',false,0)).toBe(true);
    expect(sectionStartsOpen('processing',false,0)).toBe(true);
    expect(sectionStartsOpen('approved',false,0)).toBe(false);
    expect(sectionStartsOpen('approved',true,0)).toBe(true);
    expect(sectionStartsOpen('approved',false,1)).toBe(true);
  });
});
