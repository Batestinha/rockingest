import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,expect,it,vi} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {ProcessingTimingHistory,SourceProcessing,processingHealth} from './SourceProcessing.js';
import {queueSection} from './sourceQueue.js';
import {publishPreferences} from './workspace-preferences.js';

// This assertion covers progress text, not icon rendering. The SSR test runner
// otherwise loads the hoisted CJS icon package's separate React installation.
vi.mock('lucide-react',()=>({Check:()=>null,Clock3:()=>null,History:()=>null,LoaderCircle:()=>null,RefreshCw:()=>null}));

afterEach(()=>publishPreferences({language:'pt'}));

function timingFixture(){
  const timing={startedAt:'2026-10-15T03:56:54Z',elapsedSeconds:756688,activeSeconds:2931,activeCoverage:'partial'};
  return {automatedComplete:false,verification:{completed:0,total:664},facts:{ready:10,reviewed:0},issues:[],lastProgressAt:null,
    details:{stages:[{key:'verification',state:'pending',completed:0,total:664,timing}],current:[],fullyProcessedPages:0,
      totalTiming:{...timing,startedAt:'2026-10-13T18:44:06Z',elapsedSeconds:876256},reviewTiming:timing,verificationAttempts:2,correctionAttempts:1},
    interpretation:{schemaVersion:3,units:{total:664,started:1,complete:0},findings:{resolved:0,open:0},readyFeatures:0,referenceImages:0,
      stages:{interpretation:{required:664,verified:0,blocked:0},reconciliation:{required:0,verified:0,blocked:0,sourceConflicts:0}},
      semanticProgress:{newlyVerified60:0,regressions60:0},firstPass:{accepted:0,total:1},providerCalls:{reused:0,paid:1},
      wallSeconds:13548,activeSeconds:1953}} as unknown as SourceProgress;
}
const visibleText=(markup:string)=>markup.replace(/<[^>]+>/g,'');

it('keeps review available and reports delivery and scoped refinements separately',()=>{
  publishPreferences({language:'en'});const progress=timingFixture();progress.automatedComplete=true;
  progress.facts.awaitingVerification=0;
  progress.followUp={delivery:{pending:4,failed:3,errors:[{code:'delivery_service_unavailable',count:3}]},
    work:[{kind:'access',pending:2,pages:1,failed:0},{kind:'recheck',pending:1,pages:1,failed:0}]};
  expect(queueSection(progress)).toBe('ready_for_review');
  expect(processingHealth(progress,Date.now(),true).text).toBe('Review available · delivery retrying');
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="file" onHistory={()=>{}}/>));
  expect(text).toContain('Your facts and review decisions remain available.');
  expect(text).toContain('4 climbs waiting for delivery');
  expect(text).toContain('Checking access and parking');expect(text).toContain('1 pages in scope');
  expect(text).not.toContain('All automated work is complete.');
  progress.facts.ready=0;progress.facts.reviewed=10;
  expect(queueSection(progress)).toBe('reviewed');
});

it.each([
  ['en','664 / 664 pages processed','662 pages awaiting rechecks','Review available · background activity','Pages with current checks complete'],
  ['pt','664 / 664 páginas processadas','662 páginas à espera de nova verificação','Revisão disponível · atividade em segundo plano','Páginas com as verificações atuais concluídas'],
] as const)('retains completed processing while clearly showing reopened checks in %s',(language,completed,rechecks,health,current)=>{
  publishPreferences({language});
  const progress=timingFixture();progress.automatedComplete=true;
  progress.verification.completed=2;
  progress.details!.fullyProcessedPages=664;
  progress.details!.stages[0]!.completed=2;
  progress.details!.stages[0]!.state='pending';
  progress.facts.pagesReviewed=466;progress.facts.pagesReviewable=506;
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain(completed);expect(text).toContain(rechecks);expect(text).toContain(health);
  expect(text).toContain(current);expect(text).toContain('2 / 664');
  expect(text).not.toContain('All automated work is complete.');
  expect(text).not.toContain('Todo o trabalho automático está concluído.');
  expect(progress.facts.pagesReviewed).toBe(466);
});

it.each([
  ['en','Current run elapsed: 3 h 45 min','Historical timing and page-count details','32 min 33 sec'],
  ['pt','Tempo decorrido no processamento atual: 3 h 45 min','Tempos históricos e contagem de páginas','32 min 33 s'],
] as const)('separates the current run from eight-day stage history in %s',(language,current,history,active)=>{
  publishPreferences({language});
  const markup=renderToStaticMarkup(<SourceProcessing progress={timingFixture()} kind="web" onHistory={()=>{}}/>);
  expect(visibleText(markup)).toContain(current);
  expect(visibleText(markup)).toContain(history);
  expect(visibleText(markup)).toContain(active);
  const stages=markup.match(/<ol[^>]*class="processing-stages"[\s\S]*?<\/ol>/)?.[0];
  expect(stages).toBeDefined();
  expect(visibleText(stages!)).not.toMatch(/8 d 18 h|10 d 3 h/);
});
it.each([
  ['en','Elapsed across recorded history: 8 d 18 h','Overall source history','partial history'],
  ['pt','Tempo decorrido no histórico registado: 8 d 18 h','Histórico global da fonte','histórico parcial'],
] as const)('preserves dated historical timing and partial coverage in %s',(language,elapsed,overall,partial)=>{
  publishPreferences({language});
  const text=visibleText(renderToStaticMarkup(<ProcessingTimingHistory details={timingFixture().details!}/>));
  expect(text).toContain(elapsed);expect(text).toContain(overall);expect(text).toContain(partial);
  expect(text).toContain('10 d 3 h');expect(text).toContain('2026');
});
it('uses the workflow run clock when interpretation timing is unavailable',()=>{
  publishPreferences({language:'en'});const progress=timingFixture();delete progress.interpretation;
  progress.workflow={timing:{runRealSeconds:7200,runActiveSeconds:3600,originalRealSeconds:876256,excludedSeconds:0}} as SourceProgress['workflow'];
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain('Current run elapsed: 2 h 0 min');
});
it('does not substitute the source age when no current-run clock is available',()=>{
  publishPreferences({language:'en'});const progress=timingFixture();delete progress.interpretation;
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain('Current-run timing was not recorded.');expect(text).not.toContain('Current run elapsed:');
});
it('does not call a finished workflow complete while pages are still short',()=>{
  publishPreferences({language:'en'});
  const short=timingFixture();
  short.automatedComplete=true;
  short.verification={completed:21,total:23};
  short.details!.fullyProcessedPages=21;
  const health=processingHealth(short);
  expect(health.text).toBe('21 / 23 pages processed');
  expect(health.tone).not.toBe('success');
  const done=timingFixture();
  done.automatedComplete=true;
  done.verification={completed:23,total:23};
  done.details!.fullyProcessedPages=23;
  expect(processingHealth(done)).toEqual({tone:'success',text:'Processing complete'});
  const unknown=timingFixture();
  unknown.automatedComplete=true;
  unknown.verification={completed:0,total:null};
  unknown.details!.fullyProcessedPages=0;
  expect(processingHealth(unknown).text).toBe('Processing complete');
});
it('keeps a completed run on its recorded duration',()=>{
  publishPreferences({language:'en'});const progress=timingFixture();progress.automatedComplete=true;
  if(progress.interpretation?.schemaVersion===3)progress.interpretation.wallSeconds=25;
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain('Current run elapsed: 25 sec');
});

it.each([['en','Improving extraction'],['pt','A melhorar a extração']] as const)('renders parser learning activity in %s', (language,label)=>{
  publishPreferences({language});
  const timing={startedAt:null,elapsedSeconds:40,activeSeconds:40,activeCoverage:'recorded'};
  const progress={automatedComplete:false,verification:{completed:0,total:20},facts:{ready:0,reviewed:0},issues:[],lastProgressAt:null,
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
  const progress={automatedComplete:false,verification:{completed:19,total:20},facts:{ready:10,reviewed:0},issues:[],lastProgressAt:null,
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
  expect(text).toContain('1 technical blocker remains');
  expect(text).not.toContain('All automated work is complete.');
});
it('reports automatically settled checks as finished work marked for review, not as blockers',()=>{
  publishPreferences({language:'en'});
  const timing={elapsedSeconds:60,activeSeconds:20,activeCoverage:'complete'};
  const stage={required:3,verified:1,settled:2,outstanding:0,blocked:0,sourceConflicts:0,superseded:0,startedAt:null,lastProgressAt:null};
  const progress={automatedComplete:true,verification:{completed:20,total:20},facts:{ready:10,reviewed:0},issues:[],lastProgressAt:null,
    details:{stages:[],current:[],fullyProcessedPages:20,totalTiming:timing,reviewTiming:timing,verificationAttempts:2,correctionAttempts:1},
    interpretation:{schemaVersion:3,units:{total:23,started:23,complete:23},findings:{resolved:0,open:4},
      readyFeatures:0,referenceImages:0,stages:{interpretation:{...stage,required:20,verified:19,settled:1},reconciliation:stage},
      completion:{complete:true,receipt:'r',discoveryClosed:true,outstandingWork:0,completedAt:null},
      semanticProgress:{lastAdvancedAt:null,newlyVerified60:0,regressions60:0,resolvedFindings60:0},
      providerProgress:{lastSuccessAt:null,lastFailureAt:null,running:0,succeeded60:0,failed60:0,errors60:{}},
      firstPass:{total:20,accepted:12},providerCalls:{reused:0,paid:40,invalidFormat:0},wallSeconds:60,activeSeconds:20}} as unknown as SourceProgress;
  const text=renderToStaticMarkup(<SourceProcessing progress={progress} kind="file" onHistory={()=>{}}/>).replace(/<[^>]+>/g,'');
  expect(text).toContain('3 checks finished without full AI verification; their facts are marked uncertain for review');
  expect(text).not.toContain('technical blockers remain');
  expect(text).toContain('All automated work is complete.');
});

function caboFixture(){
  const timing={startedAt:null,elapsedSeconds:60,activeSeconds:20,activeCoverage:'complete'};
  const stage=(key:string,state:string,completed:number,total:number)=>({key,state,completed,total,timing});
  const progress=timingFixture();
  progress.verification.completed=409;
  progress.facts.ready=18013;progress.lastProgressAt=new Date().toISOString();
  progress.details={...progress.details!,fullyProcessedPages:409,stages:[stage('conversion','complete',664,664),stage('capture','complete',80,80),
    stage('extraction','pending',403,664),stage('verification','pending',409,664)]} as SourceProgress['details'];
  progress.website={editions:[{language:'pt',constructed:true,readyPages:409,pages:664}]} as SourceProgress['website'];
  progress.capture={...progress.capture,pages:80} as SourceProgress['capture'];
  if(progress.interpretation?.schemaVersion===3)progress.interpretation.throughput={windows:[
    {minutes:15,extraction:{completed:2,reopened:0,net:2,pagesPerHour:8},verification:{completed:2,reopened:2,net:0,pagesPerHour:0}},
    {minutes:60,extraction:{completed:7,reopened:0,net:7,pagesPerHour:7},verification:{completed:15,reopened:10,net:5,pagesPerHour:5}}],
    activeSeconds60:{},queuedUnits:7,oldestQueuedSeconds:919,waitReason:'inference_cpu_capacity',workersAvailable:2,meanQueueSeconds60:0,maximumQueueSeconds60:0};
  progress.issues=[{kind:'wait',stage:'recheck',code:'recheck',message:'recheck work in progress',count:1,retryAt:null}] as SourceProgress['issues'];
  progress.activity='recheck work in progress';
  return progress;
}
it('answers what is ready, what is left and how fast before the details',()=>{
  publishPreferences({language:'en'});
  const markup=renderToStaticMarkup(<SourceProcessing progress={caboFixture()} kind="web" onHistory={()=>{}}/>);
  const text=visibleText(markup);
  expect(text).toContain('No climbs from this source yet · 409 / 664 pages processed');
  const climbs=caboFixture();climbs.climbs={listed:591,imported:57,complete:49,open:1397,delivering:0,failed:0,awaitingReview:0,
    reasons:[{code:'source_definition_pending',count:400},{code:'awaiting_unverified_marking',count:194}]};
  const gave=visibleText(renderToStaticMarkup(<SourceProcessing progress={climbs} kind="web" onHistory={()=>{}}/>));
  expect(gave).toContain('57 climbs in RockSuite · 1,203 on the way · 409 / 664 pages processed');
  expect(gave).toContain('194 held, waiting for RockDB and Rockdev showing unverified readings');
  expect(gave).not.toMatch(/facts ready/u);
  expect(text).toContain('In the last hour: 15 pages verified · 10 reopened for another check · about 2 d 3 h left at this pace');
  expect(text).toContain('Waiting: Waiting for the server CPU to free up');
  // An expected wait is explained once, not raised as a warning box.
  expect(markup).not.toContain('ant-alert');
  expect(text).not.toContain('inference cpu capacity');
});
it('shows verified and reopened pages when a comparison round reopens more than it verifies',()=>{
  publishPreferences({language:'en'});
  const progress=caboFixture();
  if(progress.interpretation?.schemaVersion===3)progress.interpretation.throughput!.windows[1]!.verification={completed:95,reopened:183,net:-88,pagesPerHour:-88};
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain('In the last hour: 95 pages verified · 183 reopened for another check');
  expect(text).not.toContain('left at this pace');
  expect(text).not.toContain('No net pages');
  const quiet=caboFixture();
  if(quiet.interpretation?.schemaVersion===3)quiet.interpretation.throughput!.windows[1]!.verification={completed:12,reopened:0,net:12,pagesPerHour:12};
  expect(visibleText(renderToStaticMarkup(<SourceProcessing progress={quiet} kind="web" onHistory={()=>{}}/>))).toContain('12 pages verified in the last hour · about');
});
it('shows capture first in documents and marks moving stages as in progress',()=>{
  publishPreferences({language:'en'});
  const markup=renderToStaticMarkup(<SourceProcessing progress={caboFixture()} kind="web" onHistory={()=>{}}/>);
  const stages=visibleText(markup.match(/<ol[^>]*class="processing-stages"[\s\S]*?<\/ol>/)![0]);
  expect(stages.indexOf('Website documents captured')).toBeLessThan(stages.indexOf('HTML page reconstruction'));
  expect(stages).toContain('80 / 80 documents');
  expect(stages).toContain('Pages fully extractedIn progress403 / 664 pages');
  expect(stages).toMatch(/Pages read/);
  expect(stages).not.toMatch(/individual facts/u);
  expect(stages).not.toContain('Pending');
});
it('raises a defect as an alert with its stage and retry',()=>{
  publishPreferences({language:'en'});
  const progress=caboFixture();
  progress.issues=[{kind:'defect',stage:'Pages AI verified',code:'x',message:'Model output was rejected',count:1,retryAt:null}] as SourceProgress['issues'];
  const markup=renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>);
  expect(markup).toContain('ant-alert');
  expect(visibleText(markup)).toContain('Needs attention: Model output was rejected');
});
it('shows a capture its website blocks as settled and checked weekly, not as a processing problem',()=>{
  publishPreferences({language:'en'});const progress=timingFixture();
  progress.issues=[{kind:'external',stage:'capture',code:'website_bot_challenge',message:'website bot challenge',count:1,
    retryAt:new Date(Date.now()+6*86400_000).toISOString()}];
  progress.activity='website bot challenge';
  const text=visibleText(renderToStaticMarkup(<SourceProcessing progress={progress} kind="web" onHistory={()=>{}}/>));
  expect(text).toContain('Blocked by the website (bot challenge), checked weekly');
  expect(text).toContain('capture: bot challenge · checked weekly, next check');
  expect(text).toContain('Rockingest never works around a website');
  expect(text).not.toContain('Needs attention');
});
