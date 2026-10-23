import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,expect,it,vi} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {SourceProcessing} from './SourceProcessing.js';
import {publishPreferences} from './workspace-preferences.js';

// This assertion covers progress text, not icon rendering. The SSR test runner
// otherwise loads the hoisted CJS icon package's separate React installation.
vi.mock('lucide-react',()=>({Check:()=>null,Clock3:()=>null,History:()=>null,LoaderCircle:()=>null,RefreshCw:()=>null}));

afterEach(()=>publishPreferences({language:'pt'}));
it.each([['en','Improving extraction'],['pt','A melhorar a extração']] as const)('renders parser learning activity in %s', (language,label)=>{
  publishPreferences({language});
  const timing={startedAt:null,elapsedSeconds:40,activeSeconds:40,activeCoverage:'recorded'};
  const progress={automatedComplete:false,verification:{total:20},facts:{ready:0,reviewed:0},issues:[],lastProgressAt:null,
    details:{stages:[],current:[{stage:'parser_improvement',pageId:null,pageNumber:null,attempt:2,elapsedSeconds:10}],
      fullyProcessedPages:0,totalTiming:timing,reviewTiming:timing,verificationAttempts:0,correctionAttempts:0}} as unknown as SourceProgress;
  const text=renderToStaticMarkup(<SourceProcessing progress={progress} kind="file" onHistory={()=>{}}/>).replace(/<[^>]+>/g,'');
  expect(text).toContain(label);
  expect(text).not.toContain('undefined');
});
it('keeps finished originals separate from a technically blocked comparison',()=>{
  publishPreferences({language:'en'});
  const timing={elapsedSeconds:60,activeSeconds:20,activeCoverage:'complete'};
  const stage={required:1,verified:0,outstanding:1,blocked:1,sourceConflicts:0,superseded:0,startedAt:null,lastProgressAt:null};
  const progress={automatedComplete:false,verification:{total:20},facts:{ready:10,reviewed:0},issues:[],lastProgressAt:null,
    details:{stages:[],current:[],fullyProcessedPages:19,totalTiming:timing,reviewTiming:timing,verificationAttempts:2,correctionAttempts:1},
    interpretation:{schemaVersion:3,units:{total:21,started:21,complete:20},findings:{resolved:0,open:0},
      readyFeatures:0,referenceImages:0,stages:{interpretation:{...stage,required:20,verified:20,outstanding:0,blocked:0},reconciliation:stage},
      completion:{complete:false,receipt:null,discoveryClosed:true,outstandingWork:0,completedAt:null},
      semanticProgress:{lastAdvancedAt:null,newlyVerified60:2,regressions60:1,resolvedFindings60:0},
      providerProgress:{lastSuccessAt:null,lastFailureAt:null,running:0,succeeded60:3,failed60:0,errors60:{}},
      firstPass:{total:20,accepted:12},providerCalls:{reused:0,paid:40,invalidFormat:0},wallSeconds:60,activeSeconds:20}} as unknown as SourceProgress;
  const text=renderToStaticMarkup(<SourceProcessing progress={progress} kind="file" onHistory={()=>{}}/>).replace(/<[^>]+>/g,'');
  expect(text).toContain('20 / 20 source sections and images verified');
  expect(text).toContain('0 / 1 source comparisons verified');
  expect(text).toContain('1 technical blockers remain');
  expect(text).not.toContain('All automated work is complete.');
});
