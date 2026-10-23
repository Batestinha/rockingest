import assert from 'node:assert/strict';
import test from 'node:test';
import {AgentCatalogEntrySchema,AgentConnectionCapabilitiesSchema,InterpretationProgressSchema,ProcessingDetailsSchema,ProcessingHistorySchema} from './processing.js';
import {nativeControls,nativeSettingsError} from './nativeReasoning.js';
test('parser learning is valid current activity and history without becoming a page count',()=>{
  const timing={startedAt:null,elapsedSeconds:null,activeSeconds:40,activeCoverage:'recorded'};
  const details=ProcessingDetailsSchema.parse({observedAt:'2026-10-23T12:00:00Z',stages:[],
    current:[{stage:'parser_improvement',pageId:null,pageNumber:null,attempt:2,elapsedSeconds:10}],
    verificationAttempts:0,correctionAttempts:0,reviewTiming:timing,totalTiming:timing,fullyProcessedPages:0});
  assert.equal(details.current[0]?.stage,'parser_improvement');
  const history=ProcessingHistorySchema.parse({documentId:'00000000-0000-4000-8000-000000000001',total:1,
    items:[{id:'attempt',stage:'parser_improvement',attempt:1,pageId:null,pageNumber:null,startedAt:null,finishedAt:null,
      elapsedSeconds:30,activeSeconds:30,outcome:'failed',issues:[],model:null,hasChanges:false,summary:null,commit:null}]});
  assert.equal(history.items[0]?.stage,'parser_improvement');
});
test('progress v3 distinguishes checked stages and requires its completion contract while v2 stays compatible',()=>{
  const old={schemaVersion:2,units:{total:1,started:1,complete:1},findings:{open:0,resolved:0},independentReviews:1,
    corrections:0,providerCalls:{paid:2,reused:0,invalidFormat:0},firstPass:{total:1,accepted:1},activeSeconds:20,readyFeatures:0};
  assert.equal(InterpretationProgressSchema.parse(old).schemaVersion,2);
  assert.equal(InterpretationProgressSchema.safeParse({...old,schemaVersion:3}).success,false);
  const stage={required:1,verified:0,outstanding:1,blocked:1,sourceConflicts:0,superseded:0,startedAt:null,lastProgressAt:null};
  const fresh={...old,schemaVersion:3,stages:{interpretation:{...stage,verified:1,outstanding:0,blocked:0},reconciliation:stage},
    completion:{complete:false,discoveryClosed:true,outstandingWork:0,receipt:null,completedAt:null},
    semanticProgress:{lastAdvancedAt:null,newlyVerified60:1,regressions60:0,resolvedFindings60:0},
    providerProgress:{lastSuccessAt:null,lastFailureAt:null,running:0,succeeded60:0,failed60:0,errors60:{}},waitReason:null,wallSeconds:40};
  assert.equal(InterpretationProgressSchema.parse(fresh).schemaVersion,3);
  const counts={parser_version:'fixture',parser_code_sha256:'a'.repeat(64),extractions:1,assessed:1,
    unchanged:1,corrected:0,rejected:0,missed:0,unresolved:0};
  const parserImprovement={enabled:true,versions:[{...counts,candidates:1}],jobs:{needs_baseline:1},
    activeRelease:{parser_version:'fixture',commit_sha:'b'.repeat(40),image_id:`sha256:${'c'.repeat(64)}`,activated_at:'2026-10-23T12:00:00Z'},
    components:[{...counts,component:'ocr_text',measurement_mode:'forward',observations:1,deterministic_seconds:0.25}],
    visualRuns:{complete:1},componentObservations:{reviewing:1},componentNativeCalls:[{component:'ocr_text',attempts:2,seconds:1.5}],
    scope:'Synthetic parser progress'};
  const parsed=InterpretationProgressSchema.parse({...fresh,parserImprovement});
  assert.equal(parsed.schemaVersion,3);
  if(parsed.schemaVersion===3)assert.deepEqual(parsed.parserImprovement,parserImprovement);
  assert.equal(InterpretationProgressSchema.safeParse({...fresh,parserImprovement:{...parserImprovement,unexpected:true}}).success,false);
  assert.equal(InterpretationProgressSchema.safeParse({...fresh,parserImprovement:{...parserImprovement,activeRelease:null}}).success,true);
});
test('provider catalog values are native strings, including newly introduced efforts',()=>{
  const entry=AgentCatalogEntrySchema.parse({model:'future-model',displayName:'Future',reasoningEfforts:['instant','ultra_2']});
  assert.deepEqual(nativeControls('openai','future-model','subscription',{modelCatalog:{entries:[entry]}})[0]?.options,['instant','ultra_2']);
  assert.equal(nativeSettingsError('openai','future-model','subscription',{modelCatalog:{entries:[entry]}},{'reasoning.effort':'ultra_2'}),null);
  assert.ok(nativeSettingsError('openai','future-model','subscription',{modelCatalog:{entries:[entry]}},{'reasoning.effort':'high'}));
});
test('public capabilities redact credential data and retired categories',()=>{
  const caps=AgentConnectionCapabilitiesSchema.strip().parse({tokens:'secret',modelCategories:{a:'balanced'},
    tierTests:{},accountIdentity:{email:'person@example.org',source:'user'},modelCatalog:{models:[],fetchedAt:null,stale:true,errorCode:null,source:'none'}});
  assert.equal('tokens' in caps,false);assert.equal('modelCategories' in caps,false);assert.equal('tierTests' in caps,false);
  assert.equal(caps.accountIdentity?.email,'person@example.org');
});
test('native budgets and dependent controls retain provider semantics',()=>{
  assert.equal(nativeSettingsError('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':-1}),null);
  assert.ok(nativeSettingsError('google','gemini-2.5-pro','api',{}, {'thinkingConfig.thinkingBudget':0}));
  assert.equal(nativeSettingsError('google','gemini-2.5-flash-lite','api',{}, {'thinkingConfig.thinkingBudget':0}),null);
  assert.ok(nativeSettingsError('anthropic','claude-opus-4-5','api',{}, {'thinking.budget_tokens':4096}));
  assert.equal(nativeSettingsError('anthropic','claude-opus-4-5','api',{}, {'thinking.type':'enabled','thinking.budget_tokens':4096,'output_config.effort':'high'}),null);
  assert.ok(nativeSettingsError('anthropic','claude-opus-4-5','subscription',{}, {'thinking.type':'enabled'}));
  assert.ok(nativeSettingsError('qwen','qwen3.8-plus','api',{}, {reasoning_effort:'high',thinking_budget:6000}));
  assert.ok(nativeSettingsError('openai','unknown','api',{}, {temperature:1}));
});
