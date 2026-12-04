import {randomUUID} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {describe,it,expect} from 'vitest';
import {sourceRecordContribution,type CurrentSourceFact} from '../src/source-record.js';
import {sourceRecordInformation} from '../src/source-information.js';
import {sourceCharacteristic,mergeCharacteristic} from '../src/source-characteristics.js';
import type {SourceProjectionFact} from '../src/raw-facts.js';
import {newSourceRecord,contribute} from '@batestinha/rockexplorer/climbing/record-state';

const sourceId=randomUUID(),subjectId=randomUUID(),version=randomUUID();
let sequence=0;
function row(field:string,value:unknown):CurrentSourceFact{return {sequence:++sequence,receivedAt:'2026-11-16T00:00:00Z',fact:{
  sourceSubjectId:subjectId,subjectKind:'route',observationId:randomUUID(),revisionId:randomUUID(),revision:1,
  previousRevisionId:null,sourceVersionId:version,operation:'upsert',field,value,retractionReason:null,visibility:'PUBLIC',
  uncertain:false,verificationNote:null,derivation:{origin:'SOURCE',recipe:'synthetic',inputs:[],scannerDerived:false},
  citation:{sourceDocumentId:version,pageId:randomUUID(),pageNumber:1,sourceText:'Synthetic source evidence',
    imageUrl:null,locator:{},evidenceSha256:'a'.repeat(64)},approval:{kind:'fact_decision'},
} as SourceProjectionFact};}
const characteristic=(key:string,observations:unknown[])=>({schemaVersion:1,key,valueSchemaVersion:1,value:{observations},evidence:'Synthetic reviewed statement'});
const contribution=(kind:Parameters<typeof sourceRecordContribution>[0]['kind'],rows:CurrentSourceFact[])=>sourceRecordContribution({
  key:'synthetic',sourceId,subjectId,kind,parentId:null,rows,established:true});
const fields=(kind:Parameters<typeof sourceRecordContribution>[0]['kind'],rows:CurrentSourceFact[])=>contribution(kind,rows).fields;

describe('qualified source information',()=>{
  it('checks the same timestamp cases as the Python producer against the pinned owner',()=>{
    const fixtures=JSON.parse(readFileSync(new URL('../../../engine/tests/fixtures/climbing-observation-times.json',import.meta.url),'utf8')) as {text:string;valid:boolean}[];
    for(const fixture of fixtures){
      const raw=row('characteristic',characteristic('DRYING_TIME',[{text:'Slow.',observedAt:fixture.text}]));
      const parse=()=>sourceCharacteristic(raw.fact.value,raw,sourceId);
      if(fixture.valid)expect(parse,fixture.text).not.toThrow();
      else expect(parse,fixture.text).toThrow();
    }
  });
  it('keeps separate drying estimates and source provenance, without inventing observation dates',()=>{
    const first=row('characteristic',characteristic('DRYING_TIME',[{text:'2 or 3 days in winter.',minimumHours:48,maximumHours:72}]));
    const second=row('source_drying_time','Often dry by the afternoon in summer.'),before=structuredClone([first,second]);
    const result=fields('BOULDER',[first,second]).characteristics.find(c=>c.key==='DRYING_TIME')!;
    expect(result.value).toEqual({observations:[
      {text:'2 or 3 days in winter.',minimumHours:48,maximumHours:72,sourceId,evidenceIds:[first.fact.revisionId]},
      {text:'Often dry by the afternoon in summer.',sourceId,evidenceIds:[second.fact.revisionId]},
    ]});
    expect([first,second]).toEqual(before);
    expect(()=>fields('PROBLEM',[first])).toThrow();
  });
  it('preserves explicit zero, false and source dates while keeping uncertainty visible',()=>{
    const zero=row('characteristic',characteristic('DRYING_TIME',[{text:'Immediately.',minimumHours:0,maximumHours:0,sourceDate:'Winter 2023'}]));
    const wet=row('characteristic',characteristic('WET_SENSITIVE',[{text:'The source states it is not wet-sensitive.',sensitive:false}]));
    const alternatives=row('morpho',{type:'source_alternatives',value:'Long reach',alternatives:[{value:'Short reach'}],explanation:'The printed note is unclear.'});
    expect(fields('CLIFF',[zero]).characteristics[0]!.value).toMatchObject({observations:[{minimumHours:0,maximumHours:0,sourceDate:'Winter 2023'}]});
    expect(fields('CLIFF',[wet]).characteristics[0]!.value).toMatchObject({observations:[{sensitive:false}]});
    expect(fields('PROBLEM',[alternatives]).characteristics[0]!.value).toMatchObject({observations:[
      {text:'Possible source reading: Long reach\n\nThe printed note is unclear.'},
      {text:'Possible source reading: Short reach\n\nThe printed note is unclear.'},
    ]});
  });
  it('distinguishes opening, equipping and ascent history and leaves approximate dates approximate',()=>{
    const rows=[row('opened_by','Synthetic opener'),row('opened_at','2021–25'),row('equipped_by','Synthetic equipper')];
    const result=fields('ROUTE',rows);
    expect(result.roped!.firstAscent).toBe('');
    expect(result.information!.history).toMatchObject([
      {kind:'OPENED',text:'Synthetic opener'},
      {kind:'OPENED',text:'2021–25',dateText:'2021–25'},
      {kind:'EQUIPPED',text:'Synthetic equipper'},
    ]);
    for(const event of result.information!.history!)expect(event).not.toHaveProperty('from');
    const ascent=fields('ROUTE',[...rows,row('first_ascent','FA: explicit climber, 2025.')]);
    expect(ascent.roped!.firstAscent).toBe('FA: explicit climber, 2025.');
    expect(ascent.information!.history!.at(-1)!.kind).toBe('FIRST_ASCENT');
  });
  it('retains stable entry identities across revisions and namespaces separate source observations',()=>{
    const original=row('record_information',{schemaVersion:1,history:[{id:'opening',kind:'OPENED',text:'Opened in 2020.'}]});
    const first=sourceRecordInformation('ROUTE',[original],sourceId)!,revised=structuredClone(original);
    revised.fact.revisionId=randomUUID();revised.fact.revision=2;
    revised.fact.value={schemaVersion:1,history:[{id:'opening',kind:'OPENED',text:'Opened around 2020.'}]};
    const second=sourceRecordInformation('ROUTE',[revised],sourceId)!;
    expect(second.history![0]!.id).toBe(first.history![0]!.id);
    expect(second.history![0]!.evidenceIds).toEqual([revised.fact.revisionId]);
    const other=row('record_information',original.fact.value);
    expect(new Set(sourceRecordInformation('ROUTE',[original,other],sourceId)!.history!.map(e=>e.id)).size).toBe(2);
    expect(sourceRecordInformation('ROUTE',[original],randomUUID())!.history![0]!.id).not.toBe(first.history![0]!.id);
  });
  it('removes withdrawn source information while preserving an owner-held human correction',()=>{
    const name=row('name','Synthetic route'),opening=row('opened_by','Source opener');
    const initial=newSourceRecord(subjectId,contribution('ROUTE',[name,opening]));
    expect(initial.record.information!.history![0]!.text).toBe('Source opener');
    const withdrawn=row('opened_by',null);
    withdrawn.fact={...opening.fact,operation:'retract',value:null,revision:2,previousRevisionId:opening.fact.revisionId,
      revisionId:withdrawn.fact.revisionId,retractionReason:'The source withdrew this statement.'};
    const update=contribution('ROUTE',[name,withdrawn]);
    expect(contribute(initial,update).record.information).toBeUndefined();
    const corrected={...initial,corrections:{information:{schemaVersion:1 as const,history:[
      {id:'human-history',kind:'OPENED' as const,text:'Human-corrected opening history.'},
    ]}}};
    expect(contribute(corrected,update).record.information).toEqual(corrected.corrections.information);
  });
  it('keeps rules and equipment narratives without inferring mandatory limits or unsafe condition',()=>{
    const rules=sourceRecordInformation('SECTOR',[row('capacity_limit','Usually four climbers in nesting season; exceptions by permit.'),row('site_practice','Avoid brushing after rain.')],sourceId)!;
    expect(rules.accessRules).toHaveLength(2);
    expect(rules.accessRules![0]).not.toHaveProperty('capacity');
    expect(rules.accessRules![1]).not.toHaveProperty('mandatory');
    const equipment=sourceRecordInformation('ROUTE',[row('equipment_condition','Not rebolted.')],sourceId)!;
    expect(equipment.equipment![0]).not.toHaveProperty('component');
    expect(equipment.equipment![0]).not.toHaveProperty('condition');
    expect(equipment).not.toHaveProperty('history');
    const stated=sourceRecordInformation('ROUTE',[row('record_information',{schemaVersion:1,equipment:[
      {id:'bolts',text:'Bolts appear worn.',component:'BOLTS',condition:'WORN'},
    ]})],sourceId)!;
    expect(stated.equipment![0]).toMatchObject({component:'BOLTS',condition:'WORN'});
    expect(fields('PROBLEM',[row('source_landing','Uneven rocks and grass.')]).characteristics).toEqual([]);
  });
  it('only assembles explicit problem equipment narratives and binds typed inputs to their actual revision',()=>{
    const uncertain=row('equipment_condition','No bolts?');
    uncertain.fact.uncertain=true;
    const alternatives=row('source_equipment_condition',{type:'source_alternatives',value:'No bolts',alternatives:[{value:'No belay'}]});
    expect(sourceRecordInformation('PROBLEM',[uncertain,alternatives,row('equipment_condition','')],sourceId)).toBeUndefined();
    expect(sourceRecordInformation('ROUTE',[uncertain,alternatives],sourceId)?.equipment).toHaveLength(3);
    const typed=row('record_information',{schemaVersion:1,equipment:[{
      id:'observation',text:'No anchors stated at the start.',sourceId:'unbound',evidenceIds:['unbound'],
    }]});
    expect(sourceRecordInformation('PROBLEM',[typed],sourceId)?.equipment).toMatchObject([
      {text:'No anchors stated at the start.',sourceId,evidenceIds:[typed.fact.revisionId]},
    ]);
    typed.fact.uncertain=true;
    expect(sourceRecordInformation('PROBLEM',[typed],sourceId)).toBeUndefined();
    const structured=row('record_information',{schemaVersion:1,equipment:[{
      id:'bolts',text:'Bolts appear worn.',component:'BOLTS',condition:'WORN',
    }]});
    expect(sourceRecordInformation('PITCH',[structured],sourceId)?.equipment).toMatchObject([{component:'BOLTS',condition:'WORN'}]);
    expect(()=>sourceRecordInformation('PROBLEM',[structured],sourceId)).toThrow(/Structured equipment/);
  });
  it('preserves typed capacity periods, scoped history and equipment without rewriting them',()=>{
    const value={schemaVersion:1,accessRules:[{id:'nesting',kind:'CAPACITY_LIMIT',text:'Four climbers Jan–July.',
      recurrence:{start:'01-01',end:'07-14'},capacity:{maximum:4,unit:'CLIMBERS_PER_SECTOR'}},
    {id:'rest',kind:'CAPACITY_LIMIT',text:'Ten after nesting.',recurrence:{start:'07-15',end:'12-31'},capacity:{maximum:10,unit:'CLIMBERS_PER_SECTOR'}}]};
    const result=sourceRecordInformation('SECTOR',[row('record_information',value)],sourceId)!;
    expect(result.accessRules!.map(r=>r.capacity!.maximum)).toEqual([4,10]);
    expect(result.accessRules!.map(r=>r.recurrence)).toEqual(value.accessRules.map(r=>r.recurrence));
    expect(()=>sourceRecordInformation('AREA',[row('record_information',{schemaVersion:1,history:[{id:'x',kind:'FIRST_ASCENT',text:'FA.'}]})],sourceId)).toThrow();
    expect(()=>sourceRecordInformation('SECTOR',[row('record_information',{schemaVersion:1,accessRules:[{...value.accessRules[0],kind:'CLOSURE'}]})],sourceId)).toThrow();
  });
  it('retains a shared boulder descent without guessing its mode or length',()=>{
    const narrative=fields('BOULDER',[row('descent','Descida do lado direito.')]);
    expect(narrative.information!.descents![0]).toMatchObject({text:'Descida do lado direito.'});
    expect(narrative.information!.descents![0]).not.toHaveProperty('kind');
    expect(narrative.information!.descents![0]).not.toHaveProperty('lengthMetres');
    const stated=fields('BOULDER',[row('downclimb','Destrepe pela placa do lado direito.')]);
    expect(stated.information!.descents![0]).toMatchObject({kind:'DOWNCLIMB',text:'Destrepe pela placa do lado direito.'});
    expect(narrative).not.toHaveProperty('sourceAccess');
  });
  it('allows rock type on a physical rock without turning its source quality into a climb rating',()=>{
    const result=fields('CLIFF',[row('rock_type','Granite'),row('quality','3')]);
    expect(result.characteristics.map(c=>c.key)).toEqual(['ROCK_TYPE']);
  });
  it('retains unresolved start/finish narrative and resolves source IDs only through the assembler',()=>{
    const raw=row('characteristic',characteristic('FINISH_RULE',[{text:'Finish as problem 4.',relatedSourceSubjectId:'source-problem-4'}]));
    const unresolved=sourceCharacteristic(raw.fact.value,raw,sourceId);
    expect(unresolved.value).toMatchObject({observations:[{text:'Finish as problem 4.'}]});
    expect(JSON.stringify(unresolved)).not.toContain('relatedClimbId');
    const resolved=sourceCharacteristic(raw.fact.value,raw,sourceId,id=>id==='source-problem-4'?'accepted-problem-4':undefined);
    expect(resolved.value).toMatchObject({observations:[{relatedClimbId:'accepted-problem-4'}]});
    expect(JSON.stringify(resolved)).not.toContain('relatedSourceSubjectId');
    expect(()=>sourceCharacteristic(characteristic('FINISH_RULE',[{text:'Finish as 4.',relatedClimbId:'canonical'}]),raw,sourceId)).toThrow();
  });
  it('fails on observation overflow instead of dropping later conflicting evidence',()=>{
    const raw=row('characteristic',null);
    const full=sourceCharacteristic(characteristic('MORPHO',Array.from({length:32},(_,i)=>({text:'Distinct observation '+i}))),raw,sourceId);
    const extra=sourceCharacteristic(characteristic('MORPHO',[{text:'Another observation.'}]),raw,sourceId);
    expect(()=>mergeCharacteristic(full,extra)).toThrow();
    expect(mergeCharacteristic(full,full)).toEqual(full);
    expect(()=>fields('PROBLEM',[row('morpho',{minimumHeight:1.8})])).toThrow(/requires a source statement/u);
  });
});
