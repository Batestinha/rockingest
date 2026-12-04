import {sourceAccessContributions,sameParking,type PlannedParkings,pointEntry,rockEntry,sectorEntry,LINKED_MAP_WHERE,sourceParkingKey} from '../src/source-access.js';
import {randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {assemble,assembleClimb,validate,validateGraph,type AssemblyInput,type Candidate} from '../src/assemble.js';
import type {SourceProjectionFact} from '../src/raw-facts.js';
import {newSourceRecord,contribute} from '@batestinha/rockexplorer/climbing/record-state';
import {ClimbingRecordSchema} from '@batestinha/rockexplorer/climbing/model';
import {approachLength} from '@batestinha/rockexplorer/climbing/approach-network';
import {emptySourceFields,sourceRecordContribution} from '../src/source-record.js';

const fixture=()=>{
  const sourceId=randomUUID(),version=randomUUID(),sha='a'.repeat(64);
  const ids={region:randomUUID(),area:randomUUID(),sector:randomUUID(),rock:randomUUID(),climb:randomUUID(),neighbour:randomUUID()};
  let sequence=0;
  const row=(subject:keyof typeof ids,field:string,value:unknown)=>({sequence:++sequence,receivedAt:'2026-11-14T00:00:00Z',fact:{
    sourceSubjectId:ids[subject],subjectKind:subject==='rock'?'boulder':['climb','neighbour'].includes(subject)?'problem':subject,
    observationId:randomUUID(),revisionId:randomUUID(),revision:1,previousRevisionId:null,sourceVersionId:version,
    operation:'upsert',field,value,retractionReason:null,visibility:'PUBLIC',uncertain:false,verificationNote:null,
    derivation:{origin:'SOURCE',recipe:'synthetic-reviewed-evidence',inputs:[],scannerDerived:false},
    citation:{sourceDocumentId:version,pageId:randomUUID(),pageNumber:1,sourceText:'Synthetic source evidence',imageUrl:null,locator:{},evidenceSha256:sha},
    approval:{kind:'fact_decision'},
  } as SourceProjectionFact});
  const rows=(['region','area','sector','rock','climb','neighbour'] as const).map(s=>row(s,'name',s==='climb'?'Atlantic traverse':s==='neighbour'?'Ocean arete':s));
  for(const [child,parent] of [['area','region'],['sector','area'],['rock','sector'],['climb','rock'],['neighbour','rock']] as const)
    rows.push(row(child,'subject_relation',{schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:ids[parent]}));
  rows.push(row('rock','spatial_observation',{schemaVersion:1,contract:'source.spatial-observation.v1',
    subject:{sourceSubjectId:ids.rock,kind:'boulder',parentSourceSubjectId:ids.sector},role:'subject_position',
    raw:{basis:'source_geometry',coordinateText:null,geometryText:null,precisionText:null,uncertaintyText:null,extentText:null,relativeLocation:null,crs:'EPSG:4326',datum:'WGS84',axisOrder:'longitude_latitude'},
    normalized:{crs:'EPSG:4326',geometry:{type:'Point',coordinates:[-9,38]}},sourcePrecision:null,positionalUncertainty:null,extent:null,
    normalization:{recipeVersion:'fixture',software:'fixture',softwareVersion:'1',operation:'Synthetic source position',grids:[],warnings:[]},
    unknownReasons:{crs:null,datum:null,axisOrder:null,sourcePrecision:'Not stated',positionalUncertainty:'Not stated',normalization:null,extent:'Not stated'}}));
  const input:AssemblyInput={sourceId,rows,snapshot:{sourceId,aliases:[],records:[],boundaryRecords:[],heads:[],imports:[]},
    settledSubjectIds:Object.values(ids),pendingMediaSubjects:[],photos:[]};
  return {input,ids,version,sha,row};
};
function envelope(candidate:Candidate,input:AssemblyInput,version:string,sha:string){
  const records=structuredClone(candidate.records),assessmentId=randomUUID();
  const omissions=candidate.missing.map(element=>({element,reason:'Synthetic verified source absence',sourceDocumentId:version,sourceSha256:sha,assessmentId,evidenceSha256:sha}));
  records[0]!.fields.climb!.omissions=omissions;
  for(const record of records.slice(1))if(!record.fields.parentId&&record.fields.kind!=='REGION'){
    const element=record.fields.kind==='SECTOR'?'area':record.fields.kind==='AREA'?'region':'sector';
    record.fields.parentOmission=omissions.find(o=>o.element===element)!;
  }
  for(const r of records)if(['SECTOR','AREA','REGION'].includes(r.fields.kind)){
    r.fields.container={schemaVersion:1,neighbourEvidenceIds:r.evidenceIds,boundary:{basis:'UNKNOWN',evidenceIds:[]},
      guideMaps:{status:'ABSENT',assessment:{assessmentId,sourceDocumentId:version,sourceSha256:sha,evidenceSha256:sha,reason:'Synthetic verified absence'}},
      ...(r.fields.kind==='SECTOR'?{access:{complete:false,parkingIds:[],approachIds:[],missing:['parking','approach','parking_connection','sector_border'] as ('parking'|'approach'|'parking_connection'|'sector_border')[]}}:{})};
  }
  return {schemaVersion:2,contract:'rocksuite.source-contribution.v2',idempotencyKey:randomUUID(),sourceId:input.sourceId,
    sourceDocumentId:version,sourceSha256:sha,climbId:candidate.id,revision:1,revisionId:randomUUID(),previousRevisionId:null,operation:'UPSERT',
    assembly:{id:randomUUID(),recipe:'synthetic',rulesVersion:5,dependencySha256:candidate.dependencySha256,completedAt:'2026-11-14T00:00:00Z',assessmentIds:[assessmentId]},
    records:records.map(r=>({...r,revision:1})),approvals:[{requestId:randomUUID(),authorizationId:randomUUID(),actorId:randomUUID(),payloadSha256:sha,kind:'HUMAN'}],
    sources:[{sourceDocumentId:version,sha256:sha}],releaseContextIds:[],retireLegacyContext:candidate.retireLegacyContext};
}
describe('producer-owned climb assembly',()=>{
  it('delivers literal equipment statements with separate citations on a problem and preserves its rock',()=>{
    const f=fixture(),noBolts=f.row('climb','equipment_condition','Bolt Conditions: No bolts'),
      noRebolting=f.row('climb','equipment_condition','Rebolted: No');
    f.input.rows.push(noBolts,noRebolting,f.row('rock','equipment_condition','A physical rock has no climb equipment entry.'));
    const candidate=()=>assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const first=candidate(),records=validate(envelope(first,f.input,f.version,f.sha)).records,root=records[0]!;
    expect(root.fields.kind).toBe('PROBLEM');
    expect(root.fields.roped).toBeUndefined();
    expect(root.fields.information?.equipment).toEqual([noBolts,noRebolting].map(({fact})=>({
      id:expect.stringMatching(/^source-information:[a-f0-9]{64}$/u),text:fact.value,sourceId:f.input.sourceId,
      evidenceIds:[fact.revisionId],
    })));
    expect(root.fields.information?.history).toBeUndefined();
    expect(root.evidenceIds).toEqual(expect.arrayContaining([noBolts.fact.revisionId,noRebolting.fact.revisionId]));
    expect(records.find(r=>r.fields.kind==='BOULDER')?.fields.information).toBeUndefined();
    expect(candidate()).toEqual(first);
    const replacement=f.row('climb','equipment_condition','Bolt Conditions: No bolts at time of publication');
    replacement.fact={...replacement.fact,observationId:noBolts.fact.observationId,revision:2,previousRevisionId:noBolts.fact.revisionId};
    f.input.rows.push(replacement);
    const updated=candidate().records[0]!.fields.information?.equipment;
    expect(updated).toHaveLength(2);
    expect(updated).toEqual(expect.arrayContaining([
      expect.objectContaining({id:expect.any(String),text:'Rebolted: No',evidenceIds:[noRebolting.fact.revisionId]}),
      expect.objectContaining({id:root.fields.information!.equipment![0]!.id,text:replacement.fact.value,
        evidenceIds:[replacement.fact.revisionId]}),
    ]));
  });
  it('delivers printed style and type with their own evidence while retaining normalized protection and counts',()=>{
    const f=fixture();
    for(const r of f.input.rows)if(r.fact.sourceSubjectId===f.ids.climb)r.fact.subjectKind='route';
    const source=(kind:'STYLE'|'TYPE',text:string)=>f.row('climb','record_information',{
      schemaVersion:1,classifications:[{id:kind.toLowerCase(),kind,text,sourceId:'unbound',evidenceIds:['unbound']}]});
    const adventure=source('STYLE','Adventure'),multipitch=source('TYPE','Multipitch');
    adventure.fact.subjectKind=multipitch.fact.subjectKind='route';
    f.input.rows.push(adventure,multipitch);
    const candidate=()=>assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const first=candidate(),serialized=validate(envelope(first,f.input,f.version,f.sha));
    const fields=serialized.records[0]!.fields,evidence=serialized.records[0]!.evidenceIds;
    expect(fields.roped!.protectionStyle).toBe('UNKNOWN');
    expect(fields.route).toMatchObject({statedPitchCount:null,pitchIds:[],pitchSequenceComplete:false});
    expect(fields.information!.classifications).toMatchObject([
      {kind:'STYLE',text:'Adventure',sourceId:f.input.sourceId,evidenceIds:[adventure.fact.revisionId]},
      {kind:'TYPE',text:'Multipitch',sourceId:f.input.sourceId,evidenceIds:[multipitch.fact.revisionId]}]);
    expect(evidence).toEqual(expect.arrayContaining([adventure.fact.revisionId,multipitch.fact.revisionId]));
    expect(candidate()).toEqual(first);
    for(const kind of ['sport','trad'] as const){
      const discipline=f.row('climb','discipline',kind);
      discipline.fact.subjectKind='route';
      f.input.rows.push(discipline);
      expect(candidate().records[0]!.fields.roped!.protectionStyle).toBe(kind.toUpperCase());
      f.input.rows.pop();
    }
  });
  it('retains contradictory and repeated exact grade readings on the route with attributable evidence',()=>{
    const f=fixture();
    const source=(kind:'TABLE'|'PHOTO_CAPTION',text:string)=>f.row('climb','record_information',{
      schemaVersion:1,gradeReadings:[{id:kind.toLowerCase(),kind,text,sourceId:'unbound',evidenceIds:['unbound']}]});
    const table=source('TABLE','V+V+, 6c+?/A0, 6a?'),tablePt=source('TABLE','V+V+, 6c+?/A0, 6a?');
    const caption=source('PHOTO_CAPTION','V+, 6c+?/A0, 6a?');
    const variant=source('TABLE','6a+, 6b/A1(7a), V+, V, varintr L3 e L4: 6a/A1 (6c), III');
    f.input.rows.push(table,tablePt,caption,variant);
    for(const row of f.input.rows)if(row.fact.sourceSubjectId===f.ids.climb)row.fact.subjectKind='route';
    const candidate=()=>assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const first=candidate(),root=validate(envelope(first,f.input,f.version,f.sha)).records[0]!;
    const readings=root.fields.information!.gradeReadings!;
    expect(readings).toHaveLength(3);
    for(const [kind,text,ids] of [
      ['TABLE','V+V+, 6c+?/A0, 6a?',[table.fact.revisionId,tablePt.fact.revisionId]],
      ['PHOTO_CAPTION','V+, 6c+?/A0, 6a?',[caption.fact.revisionId]],
      ['TABLE','6a+, 6b/A1(7a), V+, V, varintr L3 e L4: 6a/A1 (6c), III',[variant.fact.revisionId]],
    ] as const){
      expect(readings).toContainEqual(expect.objectContaining({kind,text,sourceId:f.input.sourceId,evidenceIds:[...ids].sort()}));
      expect(root.evidenceIds).toEqual(expect.arrayContaining([...ids]));
    }
    expect(root.fields.grade).toBeNull();
    expect(root.fields.sourceGradeFindings).toBeUndefined();
    expect(root.fields.route).toMatchObject({pitchIds:[],statedPitchCount:null});
    expect(candidate()).toEqual(first);
  });
  it('keeps normalized French, Font and independently observed grade alternatives beside literal uncertainty',()=>{
    for(const {kind,grade,system,expected} of [
      {kind:'route',grade:'6a',system:'French',expected:{system:'French',value:'6a'}},
      {kind:'problem',grade:'6B+',system:'Font',expected:{system:'Font',value:'6B+'}},
      {kind:'route',grade:{type:'source_alternatives',value:'6a',alternatives:[{value:'6a'},{value:'6b'}]},
        system:'French',expected:{system:'French',value:'6a/6b'}},
    ] as const){
      const f=fixture();
      f.input.rows.push(f.row('climb','grade',grade),f.row('climb','grade_system',system),
        f.row('climb','record_information',{schemaVersion:1,gradeReadings:[{id:'unknown',kind:'TABLE',text:'?'}]}),
        f.row('climb','source_grade_finding',{kind:'overview',printed:'6a ?',page:2}));
      for(const row of f.input.rows)if(row.fact.sourceSubjectId===f.ids.climb)row.fact.subjectKind=kind;
      const root=assembleClimb({...f.input,climbSubjectId:f.ids.climb}).records[0]!;
      expect(root.fields.grade).toEqual(expected);
      expect(root.fields.information!.gradeReadings).toMatchObject([{kind:'TABLE',text:'?'}]);
      expect(root.fields.sourceGradeFindings).toEqual([{kind:'overview',printed:'6a ?',page:2,entryGrade:null}]);
    }
  });
  it('preserves an explicitly unknown multipitch sequence on the owner route',()=>{
    const f=fixture();
    f.input.rows.push(f.row('climb','pitch_sequence',{schemaVersion:1,pitchSourceSubjectIds:[],sequenceComplete:false,statedPitchCount:null}));
    for(const r of f.input.rows)if(r.fact.sourceSubjectId===f.ids.climb)r.fact.subjectKind='route';
    const route=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(route.records[0]?.fields.route).toMatchObject({pitchIds:[],pitchSequenceComplete:false,statedPitchCount:null});
  });
  it('preserves the owner review status through validation and refuses unknown values',()=>{
    const f=fixture();
    const climb=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const base=envelope(climb,f.input,f.version,f.sha);
    const marked=(humanReview:string)=>({...base,assembly:{...base.assembly,humanReview}});
    for(const status of ['REQUIRED','SETTLED']){
      expect(validate(marked(status)).assembly.humanReview).toBe(status);
    }
    expect(validate(base).assembly).not.toHaveProperty('humanReview');
    expect(()=>validate(marked('PENDING'))).toThrow();
  });

  it('prints the canonical rock label without changing a climb label, including a route on a cliff',()=>{
    const f=fixture();
    f.input.rows.push(f.row('rock','source_label','E'),f.row('climb','source_label','7'));
    const problem=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(problem.errors).toEqual([]);
    expect(problem.records.find(r=>r.fields.kind==='BOULDER')!.fields.printedLabel).toBe('E');
    expect(problem.records[0]!.fields.printedLabel).toBe('7');
    expect(()=>validate(envelope(problem,f.input,f.version,f.sha))).not.toThrow();
    for(const row of f.input.rows)if(row.fact.sourceSubjectId===f.ids.climb)row.fact.subjectKind='route';
    const route=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(route.errors).toEqual([]);
    expect(route.records.find(r=>r.fields.kind==='CLIFF')!.fields.printedLabel).toBe('E');
    expect(route.records[0]!.fields.printedLabel).toBeUndefined();
  });
  it('uses agreeing mapped legacy rock labels and exposes a conflict instead of choosing one',()=>{
    const f=fixture(),first=randomUUID(),second=randomUUID();
    const legacy=(subject:string,label:string)=>{
      const row=f.row('rock','source_label',label);row.fact.sourceSubjectId=subject;
      return row;
    };
    f.input.rows.push(legacy(first,'L'),legacy(second,'L'));
    const outlineEvidence={[first]:f.ids.rock,[second]:f.ids.rock};
    const candidate=()=>assembleClimb({...f.input,climbSubjectId:f.ids.climb,outlineEvidence});
    const agreed=candidate();
    expect(agreed.errors).toEqual([]);
    expect(agreed.records.find(r=>r.fields.kind==='BOULDER')!.fields.printedLabel).toBe('L');
    expect(agreed.records[0]!.fields.printedLabel).toBeNull();
    expect(()=>validate(envelope(agreed,f.input,f.version,f.sha))).not.toThrow();
    f.input.rows.push(legacy(second,'N'));
    const conflicted=candidate();
    const rock=conflicted.records.find(r=>r.fields.kind==='BOULDER')!;
    expect(rock.fields.printedLabel).toBeNull();
    expect(conflicted.errors).toEqual([]);
    expect(conflicted.findings).toEqual([{code:'rock_printed_label_conflict',recordId:rock.id,name:rock.fields.name,labels:['L','N']}]);
    expect(()=>validate(envelope(conflicted,f.input,f.version,f.sha))).not.toThrow();
    f.input.rows.push(f.row('rock','source_label','E'));
    const canonical=candidate();
    expect(canonical.errors).toEqual([]);
    expect(canonical.records.find(r=>r.fields.kind==='BOULDER')!.fields.printedLabel).toBe('E');
  });
  it('keeps sector observations on the sector instead of giving every climb the same conditions',()=>{
    const f=fixture();f.input.rows.push(f.row('sector','drying_time','Two or three days after winter rain.'));
    for(const candidate of assemble(f.input)){
      expect(candidate.errors).toEqual([]);
      expect(candidate.records.find(r=>r.fields.kind==='SECTOR')!.fields.characteristics[0]!.key).toBe('DRYING_TIME');
      expect(candidate.records[0]!.fields.characteristics.some(c=>c.key==='DRYING_TIME')).toBe(false);
    }
  });
  it('resolves a start/finish reference only to an accepted same-rock problem',()=>{
    const f=fixture(),neighbour=assembleClimb({...f.input,climbSubjectId:f.ids.neighbour}).records[0]!;
    f.input.rows.push(f.row('climb','finish_rule',{text:'Finish as the neighbouring problem.',relatedSourceSubjectId:f.ids.neighbour}));
    const observation=()=>{
      const candidate=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
      expect(candidate.errors).toEqual([]);
      return candidate.records[0]!.fields.characteristics.find(c=>c.key==='FINISH_RULE')!.value;
    };
    expect(JSON.stringify(observation())).not.toContain('relatedClimbId');
    const accepted={...newSourceRecord(neighbour.id,{key:'synthetic-neighbour',revision:1,withdrawn:false,
      fields:neighbour.fields,claimIds:neighbour.evidenceIds}),independent:false};
    f.input.snapshot.records=[accepted];
    expect(observation()).toMatchObject({observations:[{relatedClimbId:neighbour.id}]});
    const connected=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(()=>validateGraph({payload:envelope(connected,f.input,f.version,f.sha),snapshot:f.input.snapshot as never})).not.toThrow();
    accepted.record.stage='ARCHIVED';
    expect(JSON.stringify(observation())).not.toContain('relatedClimbId');
    accepted.record.stage='DEVELOPMENT_ADVANCED';accepted.record.parentId=randomUUID();
    accepted.record.climb!.rockId=accepted.record.parentId;
    expect(JSON.stringify(observation())).not.toContain('relatedClimbId');
    f.input.rows.at(-1)!.fact.value={text:'Ambiguous self reference.',relatedSourceSubjectId:f.ids.climb};
    expect(JSON.stringify(observation())).not.toContain('relatedClimbId');
  });
  it('assembles one requested climb while an unrelated variant is malformed',()=>{
    const f=fixture();
    f.input.rows.push(f.row('neighbour','source_variant_of',{}));
    const before=structuredClone(f.input);
    const selected=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(selected.subjectId).toBe(f.ids.climb);
    expect(selected.errors.some(e=>e.startsWith('assembly_failed:'))).toBe(false);
    expect(selected.dependencies).not.toContain(f.ids.neighbour);
    expect(assemble(f.input).find(c=>c.subjectId===f.ids.neighbour)!.errors.some(e=>e.startsWith('assembly_failed:'))).toBe(true);
    expect(f.input).toEqual(before);
  });
  it('uses Early for source records without established development and rejects retired Potential claims',()=>{
    const f=fixture(),rows=f.input.rows.filter(r=>r.fact.sourceSubjectId===f.ids.climb);
    const input={key:'fixture',sourceId:f.input.sourceId,subjectId:f.ids.climb,kind:'PROBLEM' as const,
      parentId:null,rows,established:false};
    expect(emptySourceFields('PROBLEM','').stage).toBe('DEVELOPMENT_STARTED');
    expect(sourceRecordContribution(input).fields.stage).toBe('DEVELOPMENT_STARTED');
    expect(sourceRecordContribution({...input,established:true}).fields.stage).toBe('DEVELOPMENT_ADVANCED');
    const retired=f.row('climb','development_stage','POTENTIAL_UNVISITED');
    expect(()=>sourceRecordContribution({...input,rows:[...rows,retired]})).toThrow();
    for(const candidate of assemble(f.input))expect(candidate.records.every(r=>r.fields.stage==='DEVELOPMENT_ADVANCED')).toBe(true);
  });
  it.each([true,false])('binds parking and approaches to the completed branch with a source area of %s',sourceArea=>{
    const f=fixture();
    if(!sourceArea)f.input.rows=f.input.rows.filter(({fact})=>
      fact.sourceSubjectId!==f.ids.area && fact.sourceSubjectId!==f.ids.region &&
      !(fact.sourceSubjectId===f.ids.sector && fact.field==='subject_relation'));
    f.input.rows.push(f.row('sector','approach_route',{schemaVersion:1,name:'Cliff approach',
      parking:{name:'Car park',point:null,where:'Beside the old quarry'},directions:'Follow the quarry path.',
      minutes:null,metres:null,steepnessStars:null,safetyStars:null,line:null,lineOrigin:null}));
    const result=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(result.errors).toEqual([]);
    const branch=result.records[0]!.fields.climb!,area=result.records.find(r=>r.fields.kind==='AREA')!;
    expect(branch.areaId).toBe(area.id);
    const parking=result.records.find(r=>r.fields.kind==='PARKING')!;
    const approach=result.records.find(r=>r.fields.kind==='APPROACH')!;
    expect(parking.fields.parentId).toBe(area.id);
    expect(approach.fields.parentId).toBe(area.id);
    expect(parking.fields.sectorIds).toContain(branch.sectorId);
    expect(approach.fields.sectorId).toBe(branch.sectorId);
    const boundaryRecords=result.records.filter(r=>['SECTOR','AREA','REGION'].includes(r.fields.kind))
      .map(r=>ClimbingRecordSchema.parse({...r.fields,id:r.id,revision:1,review:'PENDING'}));
    const next=assembleClimb({...f.input,snapshot:{...f.input.snapshot,boundaryRecords},climbSubjectId:f.ids.neighbour});
    expect(next.errors).toEqual([]);
    expect(next.records[0]!.fields.climb!.areaId).toBe(area.id);
    expect(next.records.find(r=>r.fields.kind==='APPROACH')!.fields.parentId).toBe(area.id);
    for(const r of next.records.filter(r=>r.referenceRevision))expect(r.fields.review).toBeUndefined();
  });
  it('measures an approach only to its first source-supported sector border and preserves the Raw Fact',()=>{
    const f=fixture(),polygon={type:'Polygon',coordinates:[[[-9.001,37.999],[-8.999,37.999],[-8.999,38.001],[-9.001,38.001],[-9.001,37.999]]]};
    const boundary=f.row('sector','spatial_observation',{schemaVersion:1,contract:'source.spatial-observation.v1',
      subject:{sourceSubjectId:f.ids.sector,kind:'sector',parentSourceSubjectId:f.ids.area},role:'boundary',
      raw:{basis:'source_geometry',coordinateText:null,geometryText:null,precisionText:null,uncertaintyText:null,extentText:null,relativeLocation:null,crs:'EPSG:4326',datum:'WGS84',axisOrder:'longitude_latitude'},
      normalized:{crs:'EPSG:4326',geometry:polygon},sourcePrecision:null,positionalUncertainty:null,extent:polygon,
      normalization:{recipeVersion:'fixture',software:'fixture',softwareVersion:'1',operation:'Synthetic explicit boundary',grids:[],warnings:[]},
      unknownReasons:{crs:null,datum:null,axisOrder:null,sourcePrecision:'Not stated',positionalUncertainty:'Not stated',normalization:null,extent:null}});
    const claim={schemaVersion:1,name:'Coastal path',parking:{name:'Parking',point:[-9.002,38],where:'Synthetic source parking'},directions:'Follow the recorded path',
      minutes:null,metres:400,steepnessStars:null,safetyStars:null,line:{type:'LineString',coordinates:[[-9.002,38],[-9,38],[-8.998,38]]},lineOrigin:'linked-map'};
    const original=structuredClone(claim),access=f.row('sector','approach_route',claim);f.input.rows.push(boundary,access);
    const c=assemble(f.input)[0]!,path=c.records.find(r=>r.fields.kind==='PATH_SEGMENT')!,approach=c.records.find(r=>r.fields.kind==='APPROACH')!;
    expect(c.errors).toEqual([]);expect(c.access?.complete).toBe(true);
    expect(path.fields.line!.coordinates).toEqual([[-9.002,38],[-9.001,38]]);
    expect(c.access!.distances[approach.id]!.metres).toBeCloseTo(approachLength([[-9.002,38],[-9.001,38]]),6);
    expect(claim).toEqual(original);
    f.input.rows=f.input.rows.filter(r=>r!==boundary);
    const unknown=assemble(f.input)[0]!;
    expect(unknown.records.find(r=>r.fields.kind==='PATH_SEGMENT')!.fields.line).toEqual(claim.line);
    expect(unknown.access?.complete).toBe(false);expect(unknown.access?.missing).toContain('sector_border');
    f.input.rows.push(boundary);claim.parking.point=[-9,38];claim.line.coordinates=[[-9,38],[-9.0005,38]];
    const inside=assemble(f.input)[0]!;
    expect(inside.access?.complete).toBe(false);expect(inside.access?.missing).toContain('sector_border');
  });
  it('checks what a delivery changes: an unchanged rock photo may name an archived climb outside the snapshot',()=>{
    const f=fixture(),p=envelope(assemble(f.input)[0]!,f.input,f.version,f.sha);
    const rock=p.records.find(r=>['BOULDER','CLIFF'].includes(r.fields.kind))!,archived=randomUUID(),photo=randomUUID();
    const media={id:photo,assetId:photo,kind:'PHOTO' as const,status:'READY' as const,provider:'CATALOG' as const,sha256:f.sha,
      byteSize:100,mimeType:'image/jpeg',revision:1,problemIds:[archived],
      imageView:{id:photo,role:'ORIGINAL' as const,originalSha256:f.sha,processing:'READY' as const}};
    // The owner keeps a withdrawn climb as an ARCHIVED record; its assembly snapshot leaves that record out.
    const sibling={...newSourceRecord(randomUUID(),{key:'synthetic-sibling-rock',revision:1,withdrawn:false,
      fields:{...structuredClone(rock.fields),name:'Sibling rock',media:[media]},claimIds:rock.evidenceIds}),independent:false};
    const snapshot={...f.input.snapshot,records:[...f.input.snapshot.records,sibling]};
    expect(()=>validateGraph({payload:p,snapshot:snapshot as never})).not.toThrow();
    // A record the delivery itself contributes is still checked in full.
    rock.fields.media=[{...media,problemIds:[randomUUID()]}];
    expect(()=>validateGraph({payload:p,snapshot:snapshot as never})).toThrow(/Missing or invalid climbing relationship/);
  });
  it('retains unrelated source polygons without treating them as canonical container boundaries',()=>{
    const f=fixture(),p=envelope(assemble(f.input)[0]!,f.input,f.version,f.sha);
    const region=p.records.find(r=>r.fields.kind==='REGION')!;
    region.fields.spatial.footprint={type:'Polygon',coordinates:[[[0,0],[2,0],[2,2],[0,2],[0,0]]]};
    region.fields.container!.boundary={basis:'GUIDEBOOK',evidenceIds:region.evidenceIds};
    const other={...structuredClone(region.fields),id:'unrelated-region',revision:1};
    expect(()=>validateGraph({payload:p,snapshot:{...f.input.snapshot,boundaryRecords:[other]} as never})).not.toThrow();
    expect(p.records.some(r=>r.id===other.id)).toBe(false);
  });
  it('emits one climb with its connected parents and reuses their permanent identities for its neighbour',()=>{
    const f=fixture(),climbs=assemble(f.input);expect(climbs).toHaveLength(2);
    for(const c of climbs){expect(c.errors).toEqual([]);expect(c.records).toHaveLength(5);
      expect(c.records[0]!.fields.parentId).toBe(c.records.find(r=>r.fields.kind==='BOULDER')!.id);
      expect(()=>validateGraph({payload:envelope(c,f.input,f.version,f.sha),snapshot:f.input.snapshot as never})).not.toThrow();}
    expect(climbs[0]!.records.slice(1).map(r=>r.id)).toEqual(climbs[1]!.records.slice(1).map(r=>r.id));
    f.input.rows=f.input.rows.filter(r=>!['problem'].includes(r.fact.subjectKind));expect(assemble(f.input)).toEqual([]);
  });
  it('holds only the climb whose own review or media work remains unfinished',()=>{
    const f=fixture();f.input.settledSubjectIds=f.input.settledSubjectIds.filter(id=>id!==f.ids.climb);
    const climbs=assemble(f.input);expect(climbs.find(c=>c.subjectId===f.ids.climb)!.errors).toContain('unfinished_subject:'+f.ids.climb);
    expect(climbs.find(c=>c.subjectId===f.ids.neighbour)!.errors).toEqual([]);
    f.input.pendingMediaSubjects=[f.ids.neighbour];expect(assemble(f.input).find(c=>c.subjectId===f.ids.neighbour)!.errors).toContain('unfinished_media:'+f.ids.neighbour);
  });
  it('retains text-only whereabouts and creates the missing context without coordinates',()=>{
    const f=fixture();f.input.rows=[f.row('climb','source_label','12'),f.row('rock','subject_kind','boulder'),f.row('rock','location_description','Mito Alentejano, fields beyond the stone bridge'),f.row('climb','subject_relation',{relation:'parent',targetSourceSubjectId:f.ids.rock})];
    const c=assemble(f.input)[0]!;
    expect(c.errors).toEqual([]);
    expect(c.records.map(r=>r.fields.kind).sort()).toEqual(['AREA','BOULDER','PROBLEM','REGION','SECTOR']);
    expect(c.records.every(r=>r.fields.spatial.point===null)).toBe(true);
    expect(c.records[0]!.fields.name).toBe('');
    const p=envelope(c,f.input,f.version,f.sha);expect(()=>validate(p)).not.toThrow();
    expect(()=>validate({...p,facts:f.input.rows})).toThrow();
  });
  it('holds a name-only climb until its rock is established (rules 5: no "rock unknown")',()=>{
    const f=fixture();f.input.rows=[f.row('climb','name','Unlocated problem')];
    const c=assemble(f.input)[0]!;
    // Rules 4 delivered it under unlocated containers with ownership SECTOR. It now
    // waits for the native rock and whereabouts recovery these blockers schedule.
    expect([...c.errors].sort()).toEqual(['climb_location_not_established','physical_rock_unresolved']);
    expect(c.records.map(r=>r.fields.kind).sort()).toEqual(['AREA','PROBLEM','REGION','SECTOR']);
    expect(()=>validate(envelope(c,f.input,f.version,f.sha))).toThrow(/climb_physical_rock_required/);
  });
  it('keeps unnamed poster problems distinct and holds them until their rock is established',()=>{
    const f=fixture();f.input.rows=[f.row('area','name','Pedra do Urso'),f.row('region','name','Serra da Estrela')];
    for(const subject of ['climb','neighbour'] as const){
      f.input.rows.push(f.row(subject,'name','??'),f.row(subject,'subject_relation',{relation:'parent',targetSourceSubjectId:f.ids.area}));
    }
    const climbs=assemble(f.input);expect(climbs).toHaveLength(2);expect(climbs[0]!.id).not.toBe(climbs[1]!.id);
    for(const c of climbs){
      // Distinct identities and the source area are kept; without an established
      // rock neither climb may be delivered yet (rules 5).
      expect(c.errors).toEqual(['physical_rock_unresolved']);
      expect(c.records.find(r=>r.fields.kind==='AREA')?.fields.name).toBe('Pedra do Urso');
      expect(c.records[0]!.fields.name).toBe('');
      expect(c.records[0]!.fields.climb!.rockId).toBeNull();
      expect(c.records[0]!.fields.spatial.point).toBeNull();
      expect(()=>validate(envelope(c,f.input,f.version,f.sha))).toThrow(/climb_physical_rock_required/);
    }
  });
  it('publishes the whereabouts of an explicitly unnamed rock and preserves a later source name',()=>{
    const f=fixture();
    f.input.rows=f.input.rows.filter(r=>r.fact.sourceSubjectId!==f.ids.rock||
      !['name','spatial_observation'].includes(r.fact.field));
    f.input.rows.push(f.row('rock','source_name',null),f.row('rock','location_description','Slab above the waterline'));
    const candidate=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const rock=candidate.records.find(r=>r.fields.kind==='BOULDER')!.fields;
    expect(rock.name).toBe('');
    expect(rock.rock?.locationHint?.description).toBe('Slab above the waterline');
    expect(rock.spatial.point).toBeNull();
    expect(()=>validate(envelope(candidate,f.input,f.version,f.sha))).not.toThrow();
    f.input.rows.push(f.row('rock','name','Riverside slab'));
    const named=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(named.records.find(r=>r.fields.kind==='BOULDER')!.fields.name).toBe('Riverside slab');
  });
  it('retains a known upper container when the intermediate sector or area is missing',()=>{
    const f=fixture();
    f.input.rows=f.input.rows.filter(row=>row.fact.sourceSubjectId!==f.ids.area&&row.fact.sourceSubjectId!==f.ids.sector
      &&!(row.fact.sourceSubjectId===f.ids.rock&&row.fact.field==='subject_relation'));
    f.input.rows.push(f.row('rock','subject_relation',{relation:'parent',targetSourceSubjectId:f.ids.region}));
    const c=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(c.errors).toEqual([]);
    const region=c.records.find(r=>r.fields.kind==='REGION')!;
    expect(region.fields.sources.some(s=>s.subjectId===f.ids.region)).toBe(true);
    expect(c.records[0]!.fields.climb!.regionId).toBe(region.id);
    expect(()=>validate(envelope(c,f.input,f.version,f.sha))).not.toThrow();
  });
  it('holds a pitch whose route the owner does not hold as waiting for that route, never as a failure',()=>{
    const f=fixture();
    const routeId=f.ids.climb,pitchId=f.ids.neighbour;
    f.input.rows=f.input.rows.filter(row=>row.fact.field==='name'||row.fact.field==='subject_relation');
    for(const {fact} of f.input.rows){
      if(fact.sourceSubjectId===routeId)fact.subjectKind='route';
      if(fact.sourceSubjectId===pitchId){
        fact.subjectKind='pitch';
        if(fact.field==='subject_relation')fact.value={schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:routeId};
      }
    }
    const route=assembleClimb({...f.input,climbSubjectId:routeId});
    // Never delivered: the owner's snapshot has no route.
    const waiting=assembleClimb({...f.input,climbSubjectId:pitchId});
    expect(waiting.errors).toEqual(['owning_route_not_imported']);
    expect(waiting.dependencies).toContain(routeId);
    // Withdrawn since: the owner holds it archived and leaves it out of the snapshot's active context.
    f.input.snapshot.records=route.records.map(r=>({...newSourceRecord(r.id,{key:'synthetic:'+r.id,revision:1,withdrawn:false,
      fields:{...r.fields,stage:r.id===route.id?'ARCHIVED':r.fields.stage},claimIds:r.evidenceIds}),independent:false}));
    expect(assembleClimb({...f.input,climbSubjectId:pitchId}).errors).toEqual(['owning_route_not_imported']);
  });
  it('holds a pitch whose route the owner holds as another kind as waiting, never as an assembly failure',()=>{
    const f=fixture();
    const routeId=f.ids.climb,pitchId=f.ids.neighbour;
    f.input.rows=f.input.rows.filter(row=>row.fact.field==='name'||row.fact.field==='subject_relation');
    for(const {fact} of f.input.rows){
      if(fact.sourceSubjectId===routeId)fact.subjectKind='route';
      if(fact.sourceSubjectId===pitchId){
        fact.subjectKind='pitch';
        if(fact.field==='subject_relation')fact.value={schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:routeId};
      }
    }
    const route=assembleClimb({...f.input,climbSubjectId:routeId});
    // The owner holds the route's identity, but as a container (an older import of that reading).
    f.input.snapshot.records=route.records.map(r=>({...newSourceRecord(r.id,{key:'synthetic:'+r.id,revision:1,withdrawn:false,
      fields:r.id===route.id?{...emptySourceFields('SECTOR','Older reading'),sources:r.fields.sources}:r.fields,claimIds:r.evidenceIds}),independent:false}));
    const waiting=assembleClimb({...f.input,climbSubjectId:pitchId});
    expect(waiting.errors).toContain('owning_route_unresolved');
    expect(waiting.dependencies).toContain(routeId);
  });
  it('holds a pitch whose reading reaches no route as waiting for it, never as an assembly failure',()=>{
    const f=fixture();
    const pitchId=f.ids.neighbour;
    for(const {fact} of f.input.rows)if(fact.sourceSubjectId===pitchId)fact.subjectKind='pitch';
    const waiting=assembleClimb({...f.input,climbSubjectId:pitchId});
    expect(waiting.errors).toContain('owning_route_unresolved');
    expect(waiting.records).toEqual([]);
  });
  it('binds a separately described pitch to its accepted route without importing the route again',()=>{
    const f=fixture();
    const routeId=f.ids.climb,pitchId=f.ids.neighbour;
    f.input.rows=f.input.rows.filter(row=>row.fact.field==='name'||row.fact.field==='subject_relation');
    for(const {fact} of f.input.rows){
      if(fact.sourceSubjectId===routeId)fact.subjectKind='route';
      if(fact.sourceSubjectId===pitchId){
        fact.subjectKind='pitch';
        if(fact.field==='subject_relation')fact.value={schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:routeId};
      }
    }
    const route=assembleClimb({...f.input,climbSubjectId:routeId});
    expect(route.errors).toEqual([]);
    f.input.snapshot.records=route.records.map(r=>({...newSourceRecord(r.id,{key:'synthetic:'+r.id,revision:1,withdrawn:false,
      fields:r.fields,claimIds:r.evidenceIds}),independent:false}));
    const pitch=assembleClimb({...f.input,climbSubjectId:pitchId});
    expect(pitch.errors).toEqual([]);
    expect(pitch.records[0]!.fields.climb?.routeId).toBe(route.id);
    expect(pitch.records.some(r=>r.id===route.id)).toBe(false);
    expect(()=>validateGraph({payload:envelope(pitch,f.input,f.version,f.sha),snapshot:f.input.snapshot as never})).not.toThrow();
  });
  it("shows the guide's drawing of a rock on each of its climbs, but never a photograph's pending original",()=>{
    const f=fixture(),drawing=randomUUID(),pendingOriginal=randomUUID();
    const topo=(id:string,processing:'READY'|'PENDING')=>({subjectId:f.ids.rock,drawing:null,media:{id,assetId:id,kind:'TOPO' as const,
      status:'READY' as const,provider:'CATALOG' as const,sha256:f.sha,byteSize:100,mimeType:'image/jpeg',revision:1,problemIds:[],
      imageView:{id,role:'ORIGINAL' as const,originalSha256:f.sha,processing}}});
    f.input.photos=[topo(drawing,'READY'),topo(pendingOriginal,'PENDING')];
    const climbs=assemble(f.input);
    for(const c of climbs){
      const ids=c.records[0]!.fields.media.map(m=>m.id);
      expect(ids).toContain(drawing);expect(ids).not.toContain(pendingOriginal);
      expect(c.records[0]!.fields.climb?.drawings).toEqual([]);
    }
    expect(climbs.length).toBe(2);
  });
  it('binds a reviewed line to its exact photo and detects later image changes',()=>{
    const f=fixture(),photo=randomUUID();f.input.photos=[{subjectId:f.ids.climb,
      media:{id:photo,assetId:photo,kind:'PHOTO',status:'READY',provider:'CATALOG',sha256:f.sha,byteSize:100,mimeType:'image/jpeg',revision:1,problemIds:[]},
      drawing:{photoId:photo,photoSha256:f.sha,points:[{x:.1,y:.9},{x:.6,y:.1}]}}];
    const first=assemble(f.input).find(c=>c.subjectId===f.ids.climb)!;expect(first.missing).not.toContain('photograph');expect(first.missing).not.toContain('line');
    f.input.photos[0]!.media.sha256='b'.repeat(64);
    const changed=assemble(f.input).find(c=>c.subjectId===f.ids.climb)!;expect(changed.dependencySha256).not.toBe(first.dependencySha256);
    expect(()=>validate(envelope(changed,f.input,f.version,f.sha))).toThrow();
  });
  it('honours permanent merges before assembly instead of delivering the same climb twice',()=>{
    const f=fixture(),id=randomUUID();f.input.snapshot.aliases=[['climbing_ingest:'+f.input.sourceId+':'+f.ids.climb,id],['climbing_ingest:'+f.input.sourceId+':'+f.ids.neighbour,id]];
    const c=assemble(f.input);expect(c).toHaveLength(1);expect(c[0]!.id).toBe(id);expect(c[0]!.records[0]!.fields.sources).toHaveLength(2);
  });
  it('contracts parent edges internal to a permanent merge without losing the external ancestry',()=>{
    const f=fixture(),duplicate=randomUUID(),sectorId=randomUUID();
    const name=f.row('sector','name','The same sector');name.fact.sourceSubjectId=duplicate;
    const parent=f.row('sector','subject_relation',{relation:'parent',targetSourceSubjectId:f.ids.area});parent.fact.sourceSubjectId=duplicate;
    f.input.rows.push(name,parent,f.row('sector','subject_relation',{relation:'parent',targetSourceSubjectId:duplicate}));
    f.input.snapshot.aliases=[f.ids.sector,duplicate].map(id=>['climbing_ingest:'+f.input.sourceId+':'+id,sectorId]);
    f.input.settledSubjectIds.push(duplicate);
    const original=structuredClone(f.input);
    for(const c of assemble(f.input)){
      expect(c.errors).toEqual([]);
      expect(c.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(sectorId);
      expect(c.records.map(r=>r.fields.kind).sort()).toEqual(['AREA','BOULDER','PROBLEM','REGION','SECTOR']);
      expect(c.dependencies).toContain(duplicate);
      expect(()=>validateGraph({payload:envelope(c,f.input,f.version,f.sha),snapshot:f.input.snapshot as never})).not.toThrow();
    }
    expect(f.input).toEqual(original);
    // A real self-parent assertion is not evidence of two identities merging.
    f.input.rows.push(f.row('sector','subject_relation',{relation:'parent',targetSourceSubjectId:f.ids.sector}));
    expect(assemble(f.input).every(c=>c.errors.some(e=>e.startsWith('source_parent_conflict:')))).toBe(true);
  });
  it('keeps conflicting external parents unresolved after contracting an internal alias edge',()=>{
    const f=fixture(),duplicate=randomUUID(),sectorId=randomUUID(),otherArea=randomUUID();
    const name=f.row('sector','name','Same sector');name.fact.sourceSubjectId=duplicate;
    const area=f.row('area','name','Different area');area.fact.sourceSubjectId=otherArea;
    const parent=f.row('sector','subject_relation',{relation:'parent',targetSourceSubjectId:otherArea});parent.fact.sourceSubjectId=duplicate;
    f.input.rows.push(name,area,parent,f.row('sector','subject_relation',{relation:'parent',targetSourceSubjectId:duplicate}));
    f.input.snapshot.aliases=[f.ids.sector,duplicate].map(id=>['climbing_ingest:'+f.input.sourceId+':'+id,sectorId]);
    f.input.settledSubjectIds.push(duplicate,otherArea);
    expect(assemble(f.input).every(c=>c.errors.some(e=>e.startsWith('source_parent_conflict:')))).toBe(true);
  });
  it('gives an outline place its readings\' evidence and its rocks\' access, never their names, parents or identity',()=>{
    const f=fixture(),reading=randomUUID();
    const as=(subject:string,kind:string,r:ReturnType<typeof f.row>)=>({...r,fact:{...r.fact,sourceSubjectId:subject,subjectKind:kind}});
    const claim={schemaVersion:1,name:null,parking:{name:'Parking',point:null,where:'Near the lighthouse'},directions:'Walk down the coastal path',
      minutes:null,metres:null,steepnessStars:null,safetyStars:null,line:null,lineOrigin:null};
    f.input.rows.push(
      // An earlier reading of the outline sector, at the wrong level and under another parent.
      as(reading,'area',f.row('sector','name','Old reading name')),
      as(reading,'area',f.row('sector','subject_relation',{schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:f.ids.region})),
      as(reading,'area',f.row('sector','description','Sector notes from the guide')),
      as(reading,'area',f.row('sector','approach_route',claim)),
      // The same approach read again on the sector's own page, and another approach stated on its rock.
      f.row('sector','approach_route',structuredClone(claim)),
      f.row('rock','approach_route',{...claim,directions:'Abseil from the top'}));
    const input={...f.input,climbSubjectId:f.ids.climb,outlineEvidence:{[reading]:f.ids.sector},outlineAccess:{[f.ids.rock]:f.ids.sector}};
    const c=assembleClimb(input);
    expect(c.errors).toEqual([]);
    const sector=c.records.find(r=>r.fields.kind==='SECTOR')!,rock=c.records.find(r=>r.fields.kind==='BOULDER')!;
    expect(sector.fields.name).toBe('sector');
    expect(sector.fields.description).toContain('Sector notes from the guide');
    expect(sector.fields.parentId).toBe(c.records.find(r=>r.fields.kind==='AREA')!.id);
    expect(sector.fields.sources.map(s=>s.subjectId)).toEqual([f.ids.sector,reading]);
    expect(sector.aliases.some(a=>a.endsWith(':'+reading)||a.endsWith(':'+f.ids.rock))).toBe(false);
    expect(rock.aliases.some(a=>a.endsWith(':'+f.ids.rock))).toBe(true);
    const approaches=c.records.filter(r=>r.fields.kind==='APPROACH');
    expect(approaches.map(a=>a.fields.description).sort()).toEqual(['Abseil from the top','Walk down the coastal path']);
    expect(approaches.every(a=>a.fields.sectorId===sector.id)).toBe(true);
    expect(approaches.find(a=>a.fields.description==='Walk down the coastal path')!.evidenceIds).toHaveLength(2);
    expect(c.records.filter(r=>r.fields.kind==='PARKING')).toHaveLength(1);
    // The outline answered the reading's identity question: its own review need not be settled.
    expect(c.outlineSubjects).toEqual([reading]);
    expect(c.dependencies).toContain(reading);
    const unsettled=assembleClimb({...input,settledSubjectIds:input.settledSubjectIds.filter(id=>id!==f.ids.rock)});
    expect(unsettled.errors).toEqual(['unfinished_subject:'+f.ids.rock]);
    expect(assembleClimb({...input,pendingMediaSubjects:[reading]}).errors).toEqual(['unfinished_media:'+reading]);
  });
});

describe('an outline written after delivery keeps the places the owner holds',()=>{
  // Serra da Freita, 2026-11-21: the outline adopted the delivered sector, area and region as earlier readings of
  // new places, and the next assembly gave all three new ids; only a colliding parking alias kept the duplicates out.
  const as=<R extends {fact:SourceProjectionFact}>(subject:string,kind:string,r:R):R=>({...r,fact:{...r.fact,sourceSubjectId:subject,subjectKind:kind}});
  const claim={schemaVersion:1,name:null,parking:{name:'Delta Idoia (Parking)',point:null,where:'By the dam'},directions:'Follow the track',
    minutes:null,metres:null,steepnessStars:null,safetyStars:null,line:null,lineOrigin:null};
  const delivered=(parking:boolean)=>{
    const f=fixture(),reading=randomUUID(),held=randomUUID();
    const before=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const sector=before.records.find(r=>r.fields.kind==='SECTOR')!;
    f.input.rows.push(as(reading,'sector',f.row('sector','name','Delta Idoia')),
      as(reading,'sector',f.row('sector','subject_relation',{schemaVersion:1,contract:'source.subject-relation.v1',relation:'parent',targetSourceSubjectId:f.ids.area})),
      as(reading,'sector',f.row('sector','description','Granite blocks below the dam.')),
      ...(parking?[as(reading,'sector',f.row('sector','approach_route',claim))]:[]));
    f.input.snapshot.aliases=[['climbing_ingest:'+f.input.sourceId+':'+reading,held],[f.input.sourceId+':'+reading,held]];
    const heldRecord={...newSourceRecord(held,{key:'rocksuite:'+f.input.sourceId+':'+held,revision:2,withdrawn:false,
      fields:sector.fields,claimIds:sector.evidenceIds}),independent:false};
    f.input.snapshot.records=[heldRecord];
    return {f,reading,held,heldRecord,input:{...f.input,climbSubjectId:f.ids.climb,outlineEvidence:{[reading]:f.ids.sector}},newId:sector.id};
  };
  for(const parking of [true,false])it(parking?'the Serra da Freita shape: the sector stays the delivered record':
      'without a colliding parking alias (the dangerous case) the sector still stays the delivered record',()=>{
    const {f,reading,held,input,newId}=delivered(parking);
    const c=assembleClimb(input);
    expect(c.errors).toEqual([]);
    const sector=c.records.find(r=>r.fields.kind==='SECTOR')!;
    expect(sector.id).toBe(held);
    expect(sector.id).not.toBe(newId);
    expect(sector.aliases).toEqual(['climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,f.input.sourceId+':'+f.ids.sector]);
    expect(sector.fields.sources.map(s=>s.subjectId)).toEqual([f.ids.sector,reading]);
    expect(c.records.find(r=>r.fields.kind==='BOULDER')!.fields.parentId).toBe(held);
    expect(c.dependencies).toContain(f.ids.sector);
    expect(c.retireLegacyContext.some(r=>r.id===held)).toBe(false);
    // Every climb of the place, delivered before or never, is on the kept record (not only re-deliveries).
    const never=assembleClimb({...input,climbSubjectId:f.ids.neighbour});
    expect(never.errors).toEqual([]);
    expect(never.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(held);
    expect(never.id).not.toBe(c.id);
  });
  it('a genuinely new place, or one whose reading the owner does not hold, gets its own new id',()=>{
    const {f,reading,input,newId}=delivered(false);
    const fresh=assembleClimb({...input,snapshot:{...input.snapshot,aliases:[],records:[]}});
    expect(fresh.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(newId);
    const unread=assembleClimb({...input,outlineEvidence:{}});
    expect(unread.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(newId);
    expect(reading).not.toBe(f.ids.sector);
  });
  it('never revives an archived record beside a live twin of the place, and revives one that has none',()=>{
    // Cabo, 2026-11-21 (a2's census): CLIFF b25b984c "Placa Deitada", archived, still owns the earlier reading's alias
    // beside the live cb4871ec that owns the outline place's own alias.
    const {f,reading,held,heldRecord,input}=delivered(false),live=randomUUID();
    const archived={...heldRecord,record:{...heldRecord.record,stage:'ARCHIVED' as const}};
    const twin={...heldRecord,record:{...heldRecord.record,id:live}};
    const node=assembleClimb({...input,snapshot:{...input.snapshot,records:[archived,twin],
      aliases:[...input.snapshot.aliases,['climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,live]]}});
    expect(node.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(live);
    const other=randomUUID();
    f.input.rows.push(as(other,'sector',f.row('sector','description','Same place, read again.')));
    const reread=assembleClimb({...input,rows:f.input.rows,outlineEvidence:{...input.outlineEvidence,[other]:f.ids.sector},
      snapshot:{...input.snapshot,records:[archived,twin],aliases:[...input.snapshot.aliases,['climbing_ingest:'+f.input.sourceId+':'+other,live]]}});
    // Two readings, one held by the archived twin and one by the live record: the place takes the live record.
    expect(reread.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(live);
    const bothArchived=assembleClimb({...input,rows:f.input.rows,outlineEvidence:{...input.outlineEvidence,[other]:f.ids.sector},
      snapshot:{...input.snapshot,records:[archived,{...twin,record:{...twin.record,stage:'ARCHIVED' as const}}],
        aliases:[...input.snapshot.aliases,['climbing_ingest:'+f.input.sourceId+':'+other,live]]}});
    expect([held,live]).not.toContain(bothArchived.records.find(r=>r.fields.kind==='SECTOR')!.id);
    const revived=assembleClimb({...input,snapshot:{...input.snapshot,records:[archived]}});
    expect(revived.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(held);
    expect(reading).not.toBe(live);
  });
  it('keeps the exact prior owner sector for a withdrawn climb with two archived holders',()=>{
    const {f,held,heldRecord,input,newId}=delivered(false),twin=randomUUID(),second=randomUUID();
    const climb=randomUUID(),revision=randomUUID();
    f.input.rows.push(as(second,'sector',f.row('sector','description','Earlier reading of this place.')));
    const archived={...heldRecord,record:{...heldRecord.record,stage:'ARCHIVED' as const}};
    const base={...input,rows:f.input.rows,outlineEvidence:{...input.outlineEvidence,[second]:f.ids.sector},
      snapshot:{...input.snapshot,aliases:[...input.snapshot.aliases,
        [f.input.sourceId+':'+second,twin] as [string,string],
        [f.input.sourceId+':'+f.ids.climb,climb] as [string,string]],
        records:[archived,{...archived,record:{...archived.record,id:twin}}],
        heads:[{climb_id:climb,revision:2,revision_id:revision,operation:'WITHDRAW' as const,context_ids:[]}]}};
    const proof={climbId:climb,withdrawRevisionId:revision,contextIds:[held]};
    const sector=(value:Parameters<typeof assembleClimb>[0])=>
      assembleClimb(value).records.find(r=>r.fields.kind==='SECTOR')!.id;
    expect(sector({...base,archivedContext:proof})).toBe(held);
    expect(sector(base)).toBe(newId);
    expect(sector({...base,archivedContext:{...proof,withdrawRevisionId:randomUUID()}})).toBe(newId);
    expect(sector({...base,archivedContext:{...proof,contextIds:[held,twin]}})).toBe(newId);
    expect(sector({...base,archivedContext:proof,climbSubjectId:f.ids.neighbour})).toBe(newId);
  });
  it('never takes a record of another kind, or one of two records the readings disagree on',()=>{
    const {f,held,heldRecord,input,newId}=delivered(false);
    const boulder={...heldRecord,record:{...heldRecord.record,kind:'BOULDER' as const}};
    const inside=assembleClimb({...input,snapshot:{...input.snapshot,records:[boulder]}});
    expect(inside.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(newId);
    const other=randomUUID(),second=randomUUID();
    f.input.rows.push(as(second,'sector',f.row('sector','name','Delta Idoia again')));
    const twin={...heldRecord,record:{...heldRecord.record,id:other}};
    const contested=assembleClimb({...input,rows:f.input.rows,outlineEvidence:{...input.outlineEvidence,[second]:f.ids.sector},
      snapshot:{...input.snapshot,aliases:[...input.snapshot.aliases,['climbing_ingest:'+f.input.sourceId+':'+second,other]],
        records:[heldRecord,twin]}});
    const sector=contested.records.find(r=>r.fields.kind==='SECTOR')!;
    expect([held,other]).not.toContain(sector.id);
  });
});

describe('an adopted container whose outline another contributor states',()=>{
  // Serra de Sintra 48a640f1 and Serra da Freita 76286810, 2026-11-21: our honest UNKNOWN container block on a record
  // whose outline another contributor states resolved beside that outline on vendored core 2.4.4, and every climb under
  // it failed source_boundary_basis_mismatch. Core 2.4.4-boundary.1 (2.8.7's pairing, as the owner at r287) keeps the
  // outline with its stater, or with the GUIDEBOOK boundary that states it, and our claim stays strictly checked.
  // In production (census 2026-11-21: 63 records, 1072 climbs) every such outline is the owner record's own correction
  // (corrections.spatial), beside our earlier reading that states none.
  const square={type:'Polygon' as const,coordinates:[[[-9.49,38.78],[-9.48,38.78],[-9.48,38.79],[-9.49,38.79],[-9.49,38.78]]] as [number,number][][]};
  const setup=(foreign:'outline'|'guidebook'|'corrected')=>{
    const f=fixture(),held=randomUUID(),other=randomUUID();
    const before=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const sector=before.records.find(r=>r.fields.kind==='SECTOR')!;
    let state=newSourceRecord(held,{key:'climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,revision:2,withdrawn:false,
      fields:sector.fields,claimIds:sector.evidenceIds});
    const outlined={...sector.fields,spatial:{...sector.fields.spatial,footprint:square,evidenceIds:['o']},
      ...(foreign==='guidebook'?{container:{schemaVersion:1 as const,neighbourEvidenceIds:['n'],boundary:{basis:'GUIDEBOOK' as const,evidenceIds:['o']},
        guideMaps:{status:'PRESENT' as const,mapIds:[randomUUID()]}}}:{})};
    // The other guide is the older edition: on 2.4.4 our newer UNKNOWN block won `container` while its outline kept `spatial`.
    if(foreign==='corrected'){const spatial={...state.record.spatial,footprint:square};
      state={...state,corrections:{...state.corrections,spatial},record:{...state.record,spatial}};}
    else state=contribute(state,{key:(foreign==='guidebook'?'rocksuite:':'climbing_ingest:')+other+':'+randomUUID(),revision:1,withdrawn:false,
      fields:outlined as typeof sector.fields,claimIds:[],...(foreign==='guidebook'?{publicationDate:'2010'}:{})});
    const input={...f.input,climbSubjectId:f.ids.climb,
      snapshot:{...f.input.snapshot,aliases:[['climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,held] as [string,string]],records:[{...state,independent:false}]}};
    const c=assembleClimb(input);
    const payload=envelope(c,input,f.version,f.sha);
    if(foreign==='guidebook')Object.assign(payload.records.find(r=>r.id===held)!,{publicationDate:'2024'});
    return {f,held,input,c,payload};
  };
  it('another contributor\'s outline beside our UNKNOWN block passes, as the owner resolves it',()=>{
    const {held,input,c,payload}=setup('outline');
    expect(c.errors).toEqual([]);
    expect(payload.records.find(r=>r.id===held)!.fields.container!.boundary.basis).toBe('UNKNOWN');
    expect(()=>validateGraph({payload,snapshot:input.snapshot as never})).not.toThrow();
  });
  it('the owner record\'s corrected outline beside our UNKNOWN block passes',()=>{
    const {held,input,c,payload}=setup('corrected');
    expect(c.errors).toEqual([]);
    expect(payload.records.find(r=>r.id===held)!.fields.spatial.footprint??null).toBeNull();
    expect(()=>validateGraph({payload,snapshot:input.snapshot as never})).not.toThrow();
  });
  it('an older guide\'s GUIDEBOOK boundary keeps its own outline beside our newer UNKNOWN block',()=>{
    const {input,c,payload}=setup('guidebook');
    expect(c.errors).toEqual([]);
    expect(()=>validateGraph({payload,snapshot:input.snapshot as never})).not.toThrow();
  });
  it('our own claim stays strict: an UNKNOWN block with its own outline, or GUIDEBOOK without one, is refused',()=>{
    const {held,input,payload}=setup('outline');
    const own=structuredClone(payload),record=own.records.find(r=>r.id===held)!;
    record.fields.spatial={...record.fields.spatial,footprint:square,evidenceIds:['p']};
    expect(()=>validate(own)).toThrow(/source_boundary_basis_mismatch/);
    const bare=structuredClone(payload),guide=bare.records.find(r=>r.id===held)!;
    guide.fields.container!.boundary={basis:'GUIDEBOOK',evidenceIds:guide.evidenceIds.slice(0,1)};
    expect(()=>validateGraph({payload:bare,snapshot:input.snapshot as never})).toThrow(/source_boundary_basis_mismatch/);
  });
});

describe('a guide map the owner\'s catalog already provides',()=>{
  // Altos Picos, 2026-11-21: the adopted AREA abc1837b holds map adfa16c3 page 5 as provider media 49f143fa; our copy
  // d6c44b29 of the same page made the merged map name page 5 twice ("A guide figure must identify every consecutive
  // original page exactly once") and failed assembly.
  const setup=(provided:{page:number,doc?:string}|null,ours:{page:number,doc?:string})=>{
    const f=fixture(),held=randomUUID(),mapId=randomUUID(),doc=randomUUID();
    const map=(id:string,page:number,documentId:string)=>({id,assetId:id,kind:'SOURCE_MAP' as const,status:'READY' as const,
      provider:'CATALOG' as const,sha256:f.sha,byteSize:100,mimeType:'image/jpeg',revision:1,problemIds:[],
      source:{sourceId:f.input.sourceId,sourceDocumentId:documentId,role:'PAGE' as const,mapId,page,crop:null,order:0}});
    const before=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const sector=before.records.find(r=>r.fields.kind==='SECTOR')!;
    const pid=randomUUID(),providerItem=provided?map(pid,provided.page,provided.doc??doc):undefined;
    // An adopted record: the earlier reading's contribution, not one of ours.
    const state={...newSourceRecord(held,{key:'climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,revision:2,withdrawn:false,
      fields:sector.fields,claimIds:sector.evidenceIds}),independent:false,
      ...(providerItem?{providerMedia:[{provider:'CATALOG' as const,placeId:held,revision:'1',assetIds:[pid],media:[providerItem]}]}:{})};
    // As the owner resolves it, provider media is part of the record's media too.
    if(providerItem)state.record={...state.record,media:[...state.record.media,providerItem]};
    const input={...f.input,climbSubjectId:f.ids.climb,
      photos:[{subjectId:f.ids.sector,drawing:null,media:map(randomUUID(),ours.page,ours.doc??doc)}],
      snapshot:{...f.input.snapshot,aliases:[['climbing_ingest:'+f.input.sourceId+':'+f.ids.sector,held] as [string,string]],records:[state]}};
    return {f,held,mapId,pid,input};
  };
  const sectorOf=(c:Candidate)=>c.records.find(r=>r.fields.kind==='SECTOR')!;
  it('the page the provider holds goes as the provider\'s own media, so the owner keeps one',()=>{
    const {f,held,mapId,pid,input}=setup({page:5},{page:5});
    const c=assembleClimb(input);
    expect(c.errors).toEqual([]);
    const sector=sectorOf(c);
    expect(sector.id).toBe(held);
    expect(sector.fields.media.filter(m=>m.kind==='SOURCE_MAP').map(m=>m.id)).toEqual([pid]);
    const p=envelope(c,input,f.version,f.sha);
    const container=p.records.find(r=>r.id===held)!.fields.container!;
    container.guideMaps={status:'PRESENT',mapIds:[mapId]};
    expect(()=>validateGraph({payload:p,snapshot:input.snapshot as never})).not.toThrow();
    // Our own copy of that page, as before core 2.8.9: the merged map then named page 5 twice and was refused. Core 2.8.9
    // drops a SOURCE_MAP that duplicates a provider snapshot's page (guideMapPage), so the owner keeps one either way; we
    // still send the provider's own media so it never has to (train 20's core move, a2's delta (d), 2026-11-22).
    const ours=structuredClone(p);
    const record=ours.records.find(r=>r.id===held)!;
    record.fields.media=record.fields.media.map(m=>m.id===pid?input.photos[0]!.media:m);
    expect(()=>validateGraph({payload:ours,snapshot:input.snapshot as never})).not.toThrow();
  });
  it('without provider media our map is sent as it is',()=>{
    const {input}=setup(null,{page:5});
    const c=assembleClimb(input);
    expect(c.errors).toEqual([]);
    const maps=sectorOf(c).fields.media.filter(m=>m.kind==='SOURCE_MAP');
    expect(maps).toHaveLength(1);
    expect(maps[0]!.id).toBe(input.photos[0]!.media.id);
  });
  it('another page, or the same page of another document, of a map the provider holds waits with its reason',()=>{
    const page=setup({page:5},{page:6}),other=setup({page:5,doc:randomUUID()},{page:5});
    for(const {held,mapId,input} of [page,other])
      expect(assembleClimb(input).errors).toContain('guide_map_provider_conflict:'+held+':'+mapId);
  });
});

it('puts a route on a cliff even where the guide calls its rock a boulder, and leaves a problems-only boulder a boulder',()=>{
  // Only bouldering problems get a physical boulder; trad and sport are always on cliffs (user, 2026-11-20): Boulder
  // Azul (Cabo da Roca) is "a small overhanging boulder" whose climbs are roped crack lines.
  const routes=fixture();
  routes.input.rows=routes.input.rows.map(r=>r.fact.sourceSubjectId===routes.ids.climb||r.fact.sourceSubjectId===routes.ids.neighbour
    ?{...r,fact:{...r.fact,subjectKind:'route'}}:r);
  const route=assembleClimb({...routes.input,climbSubjectId:routes.ids.climb});
  const rock=route.records.find(r=>['BOULDER','CLIFF'].includes(r.fields.kind))!;
  expect(rock.fields.kind).toBe('CLIFF');
  expect(route.records.find(r=>r.fields.kind==='ROUTE')!.fields.parentId).toBe(rock.id);
  const problems=fixture();
  const problem=assembleClimb({...problems.input,climbSubjectId:problems.ids.climb});
  const boulder=problem.records.find(r=>['BOULDER','CLIFF'].includes(r.fields.kind))!;
  expect(boulder.fields.kind).toBe('BOULDER');
  // A rock the owner already holds as a cliff stays one for a problem delivered later, so its records agree.
  const cliff={...newSourceRecord(boulder.id,{key:'synthetic-rock',revision:1,withdrawn:false,
    fields:{...boulder.fields,kind:'CLIFF'},claimIds:boulder.evidenceIds}),independent:false};
  const held=assembleClimb({...problems.input,climbSubjectId:problems.ids.climb,snapshot:{...problems.input.snapshot,records:[cliff]}});
  expect(held.records.find(r=>r.id===boulder.id)!.fields.kind).toBe('CLIFF');
});

it('estimates written directions to a sector with no border from its parking to the sector\'s own point',()=>{
  // Dinossauros, Mexilhoeiro, Mito & Meca, São Pedro (2026-11-20): no outline footprint, so their written approaches
  // never reached a parking and their climbs waited for good. The connector is routed like any other (rules 5).
  const f=fixture(),parking={name:'Parking P2',where:'Rua da Santa Eufémia',sourceSubjectId:randomUUID(),point:[-9.004,38] as [number,number]};
  const claim={schemaVersion:1,name:'From P2',parking,directions:'From parking P2, take the trail uphill to the boulders.',minutes:5,metres:null,
    steepnessStars:null,safetyStars:null,line:null,lineOrigin:null};
  const ids=new Map<string,string>();
  const identity=(key:string)=>{const id=ids.get(key)??randomUUID();ids.set(key,id);return id;};
  const at=(sectorPoint:[number,number]|null)=>sourceAccessContributions({sourceId:f.input.sourceId,parentId:f.ids.area,visibility:'PUBLIC',identity,
    parkings:new Map(),key:f.ids.sector,subjectId:f.ids.sector,sectorId:f.ids.sector,rows:[f.row('sector','approach_route',claim)],
    sectorFootprint:null,sectorPoint});
  const routed=at([-9,38]);
  const segment=routed.find(r=>r.contribution.fields.kind==='PATH_SEGMENT')!;
  expect(segment.contribution.fields.generated).toBe(true);
  expect(segment.contribution.fields.line!.coordinates).toEqual([parking.point,[-9,38]]);
  expect(segment.contribution.fields.pathSections).toMatchObject([{mode:'FREE',path:{classification:'ESTIMATED_CONNECTOR'}}]);
  expect(routed.find(r=>r.contribution.fields.kind==='APPROACH')!.contribution.fields.segmentIds).toEqual([segment.id]);
  expect(at([-9.00399,38.00001]).some(r=>r.contribution.fields.kind==='PATH_SEGMENT')).toBe(false);
  expect(at(null).some(r=>r.contribution.fields.kind==='PATH_SEGMENT')).toBe(false);
  expect(pointEntry([-9.004,38],[-9,38])).toEqual([[-9.004,38],[-9,38]]);
  expect(pointEntry([-9.004,38],[-9.0039,38])).toBeUndefined();
});

it('aims written directions at the sector\'s nearest real rock when it has neither border nor point (train 20, E′)',()=>{
  const f=fixture(),parking={name:'Parking P1',where:'Rua da Santa Eufémia',sourceSubjectId:randomUUID(),point:[-9.004,38] as [number,number]};
  const claim={schemaVersion:1,name:'From P1',parking,directions:'20 minutes from parking P1.',minutes:20,metres:null,
    steepnessStars:null,safetyStars:null,line:null,lineOrigin:null};
  const ids=new Map<string,string>();
  const identity=(key:string)=>{const id=ids.get(key)??randomUUID();ids.set(key,id);return id;};
  const at=(sectorPoint:[number,number]|null,sectorRocks:[number,number][])=>sourceAccessContributions({sourceId:f.input.sourceId,
    parentId:f.ids.area,visibility:'PUBLIC',identity,parkings:new Map(),key:f.ids.sector,subjectId:f.ids.sector,sectorId:f.ids.sector,
    rows:[f.row('sector','approach_route',claim)],sectorFootprint:null,sectorPoint,sectorRocks});
  const line=(r:ReturnType<typeof at>)=>r.find(x=>x.contribution.fields.kind==='PATH_SEGMENT')?.contribution.fields.line?.coordinates;
  expect(line(at(null,[[-8.99,38],[-9.001,38.001]]))).toEqual([parking.point,[-9.001,38.001]]);
  expect(line(at([-9,38],[[-9.001,38.001]])),'the sector\'s own point comes first').toEqual([parking.point,[-9,38]]);
  expect(line(at(null,[])),'no real rock, no walk').toBeUndefined();
  expect(rockEntry([-9.004,38],[[-9.0039,38]]),'a rock at the parking needs no walk').toBeUndefined();
  expect(sectorEntry([-9.004,38],{point:null,rocks:[[-9,38],[-8.9,38]]})).toEqual([[-9.004,38],[-9,38]]);
});

it('keeps a named guide parking across sectors and estimates only between two established endpoints',()=>{
  const f=fixture(),parking={name:'Church car park',where:'By the gate',sourceSubjectId:randomUUID(),point:[-9.004,38] as [number,number]};
  const claim={schemaVersion:1,name:'Gate walk',parking,directions:'Follow the wall to the crag.',minutes:12,metres:null,steepnessStars:null,safetyStars:null,
    line:null,lineOrigin:null};
  const ids=new Map<string,string>();
  const identity=(key:string)=>{const id=ids.get(key)??randomUUID();ids.set(key,id);return id;};
  const parkings:PlannedParkings=new Map();
  const base={sourceId:f.input.sourceId,parentId:f.ids.area,visibility:'PUBLIC' as const,identity,parkings};
  const footprint={type:'Polygon' as const,coordinates:[[[-9.001,37.999],[-8.999,37.999],[-8.999,38.001],[-9.001,38.001],[-9.001,37.999]]] as [number,number][][]};
  const rows=(sectorId:string,withBoundary:boolean,name:string)=>sourceAccessContributions({...base,key:sectorId,subjectId:sectorId,sectorId,
    rows:[f.row('sector','approach_route',{...claim,parking:{...parking,name}})],sectorFootprint:withBoundary?footprint:null});
  const first=rows(f.ids.sector,false,parking.name);
  expect(first.find(r=>r.contribution.fields.kind==='APPROACH')!.contribution.fields).toMatchObject({description:claim.directions,segmentIds:[]});
  expect(first.some(r=>r.contribution.fields.kind==='PATH_SEGMENT')).toBe(false);
  const second=rows(f.ids.neighbour,true,'Church parking');
  const segment=second.find(r=>r.contribution.fields.kind==='PATH_SEGMENT')!;
  expect(segment.contribution.fields.pathSections).toMatchObject([{mode:'FREE',path:{segmentId:segment.id,revision:1,classification:'ESTIMATED_CONNECTOR'}}]);
  expect(segment.contribution.fields.line!.coordinates[0]).toEqual(parking.point);
  expect(segment.contribution.fields.line!.coordinates[1]![0]).toBeCloseTo(-9.001,5);
  expect([...parkings.values()][0]!.contribution.fields.sectorIds.sort()).toEqual([f.ids.sector,f.ids.neighbour].sort());
  expect(parkings.size).toBe(1);
});

describe('one parking per source, however many readings name it (sidecar-e7, 2026-11-21)',()=>{
  // Monte da Cruz: the P2 pin its page 19 prints is the "Place P" Dinossauros' page 3 prints, at the same coordinates; read
  // twice, it became 8b635617 beside the live 650cfebe, and the owner refused eight deliveries (duplicate_container_same_source).
  const f=fixture(),P2=[-9.427861,38.754778] as [number,number],P1=[-9.434685,38.752446] as [number,number];
  const served=(name:string,point:[number,number])=>({schemaVersion:1,evidence:'P / N9-1 350m',parking:{name,where:`(${point[1]}, ${point[0]})`,
    sourceSubjectId:randomUUID(),point}});
  const ids=new Map<string,string>();
  const identity=(key:string)=>{const id=ids.get(key)??randomUUID();ids.set(key,id);return id;};
  const statement=(sectorId:string,claims:ReturnType<typeof served>[],extra:Partial<Parameters<typeof sourceAccessContributions>[0]>={})=>
    sourceAccessContributions({sourceId:f.input.sourceId,parentId:f.ids.area,visibility:'PUBLIC',identity,key:sectorId,subjectId:sectorId,
      sectorId,rows:claims.map(c=>f.row('sector','served_by_parking',c)),parkings:new Map(),...extra});
  const parkingsOf=(rows:ReturnType<typeof sourceAccessContributions>)=>rows.filter(r=>r.contribution.fields.kind==='PARKING');
  it('two printed pins of one parking, in one projection, are one PARKING serving both sectors',()=>{
    const parkings:PlannedParkings=new Map();
    const dino=parkingsOf(statement(f.ids.sector,[served('Place P',P2)],{parkings}));
    const mdc=parkingsOf(statement(f.ids.neighbour,[served('place  P',P2)],{parkings}));
    expect(dino).toHaveLength(1);
    expect(mdc).toEqual([]);  // no second record: the first serves this sector too
    expect([...new Set([...parkings.values()].map(p=>p.id))]).toEqual([dino[0]!.id]);
    expect([...parkings.values()][0]!.contribution.fields.sectorIds.sort()).toEqual([f.ids.sector,f.ids.neighbour].sort());
  });
  it("in its own projection, a sector reuses the owner's live parking of that name within its radius",()=>{
    const live={id:randomUUID(),name:'Place P',point:[P2[0]+0.0002,P2[1]] as [number,number]};
    const mdc=parkingsOf(statement(f.ids.neighbour,[served('Place P',P2)],{ownerParkings:[live]}));
    expect(mdc.map(r=>r.id)).toEqual([live.id]);
  });
  it('a parking of the same name far away, or of another name at the same place, is its own',()=>{
    const live={id:randomUUID(),name:'Place P',point:P2};
    const far=parkingsOf(statement(f.ids.neighbour,[served('Place P',P1)],{ownerParkings:[live]}));
    expect(far.map(r=>r.id)).not.toContain(live.id);
    const other=parkingsOf(statement(f.ids.neighbour,[served('Parque da Igreja',P2)],{ownerParkings:[live]}));
    expect(other.map(r=>r.id)).not.toContain(live.id);
    expect(sameParking('Place P',null,[live])).toBeUndefined();
  });
});

describe("a place this source holds, with a distance, is no description paragraph (sidecar-e7, 2026-11-22)",()=>{
  it("the sector's access keeps the guide's words and drops the map's 'rock (350m)' label",()=>{
    const f=fixture();
    // The fixture's boulder is named "rock": "rock (350m)" names a place this source holds; "Rappel (30 mts)" names none.
    f.input.rows.push(f.row('sector','access','rock (350m)'),f.row('sector','access','Rappel (30 mts)'),f.row('sector','access','Seguir o trilho até à praia.'));
    const sector=assembleClimb({...f.input,climbSubjectId:f.ids.climb}).records.find(r=>r.fields.kind==='SECTOR')!;
    expect(sector.fields.description.split('\n\n').filter(p=>p.startsWith('Access: ')))
      .toEqual(['Access: Rappel (30 mts)','Access: Seguir o trilho até à praia.']);
  });
});

describe("a linked map's parking pin has no description of ours (sidecar-e7, 2026-11-22: Parking Pirolita)",()=>{
  const f=fixture(),point=[-9.4977,38.7806] as [number,number];
  const claim=(where:string|null)=>({schemaVersion:1,evidence:'the trail Pirolita starts here on the map the guide links to',
    parking:{name:'Parking Pirolita',where,point}});
  const parkingOf=(where:string|null)=>sourceAccessContributions({sourceId:f.input.sourceId,parentId:f.ids.area,visibility:'PUBLIC',
    identity:()=>randomUUID(),key:f.ids.sector,subjectId:f.ids.sector,sectorId:f.ids.sector,parkings:new Map(),
    rows:[f.row('sector','served_by_parking',claim(where))]}).find(r=>r.contribution.fields.kind==='PARKING')!;
  it('the producer phrase is never the description; the guide\'s own words are',()=>{
    expect(parkingOf(LINKED_MAP_WHERE).contribution.fields.description).toBe('');
    expect(parkingOf('Junto ao farol, no fim da estrada.').contribution.fields.description).toBe('Junto ao farol, no fim da estrada.');
    expect(parkingOf(null).contribution.fields.description).toBe('');
  });
  it("the phrase stays in the parking's identity: the same five parkings, not new ones",()=>{
    expect(sourceParkingKey(f.input.sourceId,claim(LINKED_MAP_WHERE).parking))
      .not.toBe(sourceParkingKey(f.input.sourceId,claim(null).parking));
  });
});

describe("a container the owner already holds for this source under the same name and parent is that record",()=>{
  // Baía do Mexilhoeiro, 2026-11-21: the outline's "Porco Voador" and "Preto e Branco" minted new sectors beside the ones the
  // source's earlier pipeline delivered under the same area; the owner refuses the second (duplicate_container_same_source).
  const held=(name:string,twice=false)=>{
    const f=fixture();
    const before=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const byKind=(kind:string)=>before.records.find(r=>r.fields.kind===kind)!;
    const regionId=randomUUID(),areaId=randomUUID(),sectorId=randomUUID(),other=randomUUID();
    type Fields=ReturnType<typeof byKind>['fields'];
    const record=(id:string,_kind:string,fields:Fields,parentId:string|null,label=fields.name)=>
      ({...newSourceRecord(id,{key:'climbing_ingest:'+f.input.sourceId+':'+randomUUID(),revision:1,withdrawn:false,
        fields:{...fields,parentId,name:label},claimIds:[]}),independent:false});
    f.input.snapshot.aliases=[['climbing_ingest:'+f.input.sourceId+':'+f.ids.region,regionId],['climbing_ingest:'+f.input.sourceId+':'+f.ids.area,areaId]];
    f.input.snapshot.records=[record(regionId,'REGION',byKind('REGION').fields,null),record(areaId,'AREA',byKind('AREA').fields,regionId),
      record(sectorId,'SECTOR',byKind('SECTOR').fields,areaId,name),...(twice?[record(other,'SECTOR',byKind('SECTOR').fields,areaId,name)]:[])];
    return {f,sectorId,areaId,newId:byKind('SECTOR').id};
  };
  it('the same name under the same parent: the owner record, its boulder under it',()=>{
    const {f,sectorId}=held('sector');
    const c=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    expect(c.records.find(r=>r.fields.kind==='SECTOR')!.id).toBe(sectorId);
    expect(c.records.find(r=>r.fields.kind==='BOULDER')!.fields.parentId).toBe(sectorId);
  });
  it('a different name keeps its own identity (its name goes to the owner as a proposal), and so do two same-named records',()=>{
    for(const [name,twice] of [['Boulder Caos',false],['sector',true]] as const){
      const {f,sectorId,newId}=held(name,twice);
      const sector=assembleClimb({...f.input,climbSubjectId:f.ids.climb}).records.find(r=>r.fields.kind==='SECTOR')!;
      expect(sector.id).not.toBe(sectorId);
      expect(sector.id).toBe(newId);
    }
  });
});

describe("a part of a declared book takes the book's region and areas any other part already holds",()=>{
  // Pedra do Urso, 2026-11-21: one guide split into three files; sectubaraog and sectdesertos each read their own
  // "Serra da Estrela" › "Pedra do Urso" beside the live f5a4f7b1 › 233739f0 that pdurso delivered, so delivering them
  // would have duplicated both at the owner (its same-source refusal does not see another part).
  const book=(areaName?:string,twice=false)=>{
    const f=fixture();
    const before=assembleClimb({...f.input,climbSubjectId:f.ids.climb});
    const byKind=(kind:string)=>before.records.find(r=>r.fields.kind===kind)!;
    const regionId=randomUUID(),areaId=randomUUID(),sectorId=randomUUID();
    const area=areaName??byKind('AREA').fields.name;
    const bookRecords=[{id:regionId,kind:'REGION',name:byKind('REGION').fields.name,parentId:null,stage:'DEVELOPMENT_ADVANCED'},
      {id:areaId,kind:'AREA',name:area,parentId:regionId,stage:'DEVELOPMENT_ADVANCED'},
      ...(twice?[{id:randomUUID(),kind:'AREA',name:area,parentId:regionId,stage:'DEVELOPMENT_ADVANCED'}]:[]),
      {id:sectorId,kind:'SECTOR',name:byKind('SECTOR').fields.name,parentId:areaId,stage:'DEVELOPMENT_ADVANCED'}];
    return {f,before,byKind,regionId,areaId,sectorId,bookRecords};
  };
  it("the same names under the same parents: the other part's records, top down",()=>{
    const {f,regionId,areaId,sectorId,bookRecords}=book();
    const c=assembleClimb({...f.input,bookRecords,climbSubjectId:f.ids.climb});
    const of=(kind:string)=>c.records.find(r=>r.fields.kind===kind)!;
    expect(of('REGION').id).toBe(regionId);
    expect(of('AREA').id).toBe(areaId);
    expect(of('AREA').fields.parentId).toBe(regionId);
    expect(of('SECTOR').id).toBe(sectorId);
    expect(of('BOULDER').fields.parentId).toBe(sectorId);
  });
  it('a differently named area, or two same-named ones, adopt nothing below the region; no book, no change',()=>{
    for(const [name,twice] of [['Penedo do Urso',false],[undefined,true]] as const){
      const {f,before,regionId,areaId,sectorId,bookRecords}=book(name,twice);
      const c=assembleClimb({...f.input,bookRecords,climbSubjectId:f.ids.climb});
      const of=(kind:string)=>c.records.find(r=>r.fields.kind===kind)!;
      expect(of('REGION').id).toBe(regionId);
      expect(of('AREA').id).not.toBe(areaId);
      expect(of('AREA').id).toBe(before.records.find(r=>r.fields.kind==='AREA')!.id);
      expect(of('SECTOR').id).not.toBe(sectorId);
    }
    const {f,before}=book();
    expect(assembleClimb({...f.input,climbSubjectId:f.ids.climb}).records.map(r=>r.id)).toEqual(before.records.map(r=>r.id));
  });
});
