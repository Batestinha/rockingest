import {ClimbingKindSchema,DevelopmentStageSchema,RecordFieldsSchema,PolygonSchema,type ClimbingKind,type RecordFields} from '@batestinha/rockexplorer/climbing/model';
import {SourceSpatialObservationV1Schema} from '@batestinha/rockexplorer/climbing/spatial-observations';
import type {SourceProjectionFact} from './raw-facts.js';
import {CharacteristicMutationValueSchema} from '@batestinha/rockexplorer/climbing/characteristics';
import {assertClimbingCharacteristics,canonicalSourceKind,climbingCharacteristicAppliesTo} from '@batestinha/rockexplorer/climbing/characteristic-registry';
import {qualityFromPrinted,rockTypeFromPrinted} from '@batestinha/rockexplorer/climbing/source-characteristics';
import {gradeRange} from '@batestinha/rockexplorer/climbing/grade-normalize';
import {sourceSubjectPlace,type SourceSubjectFact} from '@batestinha/rockexplorer/source-subject';
import {z} from 'zod';
import {RopedClimbSchema,CliffDetailsSchema,isClimb,isRopedClimb,emptyRopedClimb,emptyRouteStructure} from '@batestinha/rockexplorer/climbing/roped-model';
import {canonicalValue,type Contribution} from '@batestinha/rockexplorer/climbing/record-state';
import {unsupportedSourceGuess} from './source-integrity.js';
import {bindSourceObservation,sourceRecordInformation} from './source-information.js';
import {narrativeCharacteristic,mergeCharacteristic,sourceCharacteristic,type ResolveRelatedProblem} from './source-characteristics.js';

export type CurrentSourceFact={sequence:number;receivedAt:string;fact:SourceProjectionFact};
export const sourceRecordKind=(value:string):ClimbingKind=>ClimbingKindSchema.parse(canonicalSourceKind(value));
const ProblemValue=z.object({name:z.string().max(240).nullable(),description:z.string().max(100_000).nullable(),
  gradeValue:z.string().max(100).nullable(),gradeSystem:z.string().max(100).nullable()}).passthrough();
const NameNote=z.object({schemaVersion:z.literal(1),printed:z.string().max(240),characteristic:z.enum(['SIT_START','TRAVERSE']).nullable()}).passthrough();
const GradeFinding=z.object({kind:z.enum(['overview','misread','unclear']),printed:z.string(),page:z.number().int().positive().nullable().optional(),
  entryGrade:z.string().max(100).nullable().optional()}).passthrough();
const ParkingValue=z.object({name:z.string().min(1).max(240),notes:z.string().max(100_000).nullable(),placeSourceId:z.string().min(1).max(240)}).passthrough();
/** Older reviewed-development payloads bundled scalar fields in one fact. Keep
 * the signed fact intact and resolve its values in this Rockingest assembly adapter. */
/** A map's arrow to a neighbouring place ("Cavaleiro Monge >", "< P1 (950m)", "Dinossauros ↗"): read from a map as
 * access, but no direction a person reads as text. It stays a fact for the access reading (sector_access.direction_label,
 * which refuses it as a walk) and is never a description paragraph (sidecar-e7, 2026-11-22). An arrow, at most six words
 * and sixty characters outside brackets. */
const ARROWS=/[<>←→⟵⟶↗↖↘↙⇒⇐]/u;
// A parking's distance printed on a map ("P1 (550m)", "P 300m", "P2 (1,1Km)") is a map label by construction. Any other
// "Name (distance)" stays text: the guide prints that same shape as text ("Éden (350m)", "Rappel (30 mts)").
const PARKING_DISTANCE=/^P\d{0,2}\s*\(?\s*\d+(?:[.,]\d+)?\s*(?:m|km|mts)\s*\)?$/iu;
export function mapDirectionLabel(text:string):boolean{
  const bare=text.replace(/\([^)]*\)/gu,' ').trim();
  return ARROWS.test(bare)&&(bare.match(/[\p{L}\p{N}_]+/gu)??[]).length<=6&&bare.length<=60||PARKING_DISTANCE.test(text.trim());
}

/** A place this source holds with its distance ("Éden (350m)", "Grande Chefe (40m)", "Purgatório 200m") is a map's
 * direction label (sidecar-e7, 2026-11-22). The same shape naming no place is text: "Rappel (30 mts)", "Acesso 15mts". */
const PLACE_DISTANCE=/^(.+?)\s*\(?\s*\d+(?:[.,]\d+)?\s*(?:m|km|mts)\s*\)?$/iu;
export function placeDistanceLabel(text:string,isPlaceName?:(name:string)=>boolean):boolean{
  const found=isPlaceName?PLACE_DISTANCE.exec(text.trim()):null;
  return Boolean(found&&isPlaceName!(found[1]!.trim()));
}

/** The reader's own description of a map ("Map shows road N9-1 …", "From P1, the mapped track runs north …",
 * "O mapa assinala …", "Covilhã - 7Km, no sentido da seta … no mapa"): not the guide's words, so no description
 * paragraph; it stays a fact for the access reading (sidecar-e7, 2026-11-22: 21 of 22 marker hits read and confirmed). A
 * guide sentence that mentions its map ("tal como sinalizado no mapa", "see the approach map", "marked on the map") stays.
 * Train 20's quote check (description text only from statements verbatim in their anchor) is the general rule. */
const MAP_PARAPHRASE=new RegExp(['\\bmapped\\b','\\bdrawn\\b','\\blabell?ed\\b','\\broad network shown\\b','\\bsector map\\s*[:;]',
  '\\bmap shows\\b','\\b(?:path|trail|track|road) on the map\\b','\\bis marked\\s*[\'"«‘“<]',
  '\\bo mapa(?: de situação)? (?:mostra|assinala)\\b','\\bseta\\b[^.]*\\bno mapa\\b','\\bsector map\\b[^.]*\\bruns\\b'].join('|'),'iu');
export function mapParaphrase(text:string):boolean{return MAP_PARAPHRASE.test(text);}

const sameText=(text:string)=>text.normalize('NFC').replace(/\s+/gu,' ').trim().toLocaleLowerCase('pt');

/** The statements kept under one label once `text` is read: a text another already contains is that statement. */
export function keepStatement(kept:readonly string[],text:string):string[]{
  const plain=sameText(text);
  if(kept.some(other=>sameText(other).includes(plain)))return [...kept];
  const shorter=kept.findIndex(other=>plain.includes(sameText(other)));
  if(shorter<0)return [...kept,text];
  return [...kept.slice(0,shorter),text,...kept.slice(shorter+1).filter(other=>!plain.includes(sameText(other)))];
}

export function sourceScalarFacts(rows:readonly CurrentSourceFact[]):SourceSubjectFact[]{
  rows=rows.filter(row=>!unsupportedSourceGuess(row));
  // A parking symbol extracted as a generic place is an access object. A
  // parking reference on a sector, area or boulder does not change that kind.
  const parking=rows.some(({fact})=>fact.operation==='upsert'&&fact.subjectKind==='place'&&fact.field==='spatial_observation'&&
    (fact.value as {role?:string})?.role==='parking');
  return rows.flatMap(({sequence,fact}):SourceSubjectFact[]=>{
    const value={sequence,subjectKind:parking&&fact.subjectKind==='place'?'parking':fact.subjectKind,field:fact.field,value:fact.value,operation:fact.operation};
    if(fact.operation!=='upsert')return [value];
    if(fact.field==='climbing_problem'){
      const problem=ProblemValue.parse(fact.value);
      return [value,...[['name',problem.name],['description',problem.description],['grade',problem.gradeValue],['grade_system',problem.gradeSystem]]
        .flatMap(([field,text])=>text?[{...value,field:field!,value:text}]:[])];
    }
    if(fact.field==='access_context'){
      const parking=ParkingValue.parse(fact.value);
      return [value,{...value,field:'name',value:parking.name},{...value,field:'description',value:parking.notes??''}];
    }
    return [value];
  });
}
export function emptySourceFields(kind:ClimbingKind,name:string):RecordFields{
  return {kind,name,description:'',parentId:null,visibility:'PUBLIC',stage:'DEVELOPMENT_STARTED',generated:false,
    spatial:{point:null,footprint:null,horizontalUncertaintyMetres:null,precision:'UNKNOWN',evidenceIds:[]},
    sources:[],characteristics:[],media:[],establishment:[],grade:null,sectorIds:[],sectorId:null,parkingId:null,segmentIds:[],line:null};
}

/** Resolution of one retained source subject. Topology may supply a display
 * outline, but only its source-stated measurements enter establishment evidence.
 * Media associations are attached by the climb assembler; editor corrections remain with the owner. */
export function sourceRecordContribution(input:{key:string;sourceId:string;subjectId:string;kind:ClimbingKind;parentId:string|null;
  rows:readonly CurrentSourceFact[];established:boolean;generated?:boolean;dropInapplicableCharacteristics?:boolean;
  resolveRelatedProblem?:ResolveRelatedProblem;
  /** Whether a name is a place this source holds: "Éden (350m)" is then a map's direction label, not text. */
  isPlaceName?:(name:string)=>boolean;
  display?:Pick<RecordFields['spatial'],'point'|'footprint'>&{sketch?:boolean|undefined}}):Contribution{
  const rows=[...input.rows].sort((a,b)=>a.sequence-b.sequence),active=rows.filter(r=>r.fact.operation==='upsert'&&!unsupportedSourceGuess(r));
  const scalar=sourceScalarFacts(rows),resolved=sourceSubjectPlace(scalar);
  const fields=emptySourceFields(input.kind,resolved.name);
  fields.parentId=input.parentId;fields.generated=input.generated??false;
  fields.sources=[{sourceId:input.sourceId,subjectId:input.subjectId}];
  // Retain source spatial observations verbatim. The shared owner derives
  // container display geometry from children, including for imported groups.
  const shown=input.display&&(input.display.point||!resolved.position)?input.display:undefined;
  const point=shown?shown.point:resolved.position,footprint=shown?shown.footprint:PolygonSchema.nullable().parse(resolved.footprint);
  const uncertainty=canonicalValue(point)===canonicalValue(resolved.position)?resolved.positionUncertaintyMetres:null;
  // A container shown where its sketch-placed boulders are is itself only sketch-placed (the tree says so).
  const sketch=shown?Boolean(shown.sketch)||canonicalValue(point)===canonicalValue(resolved.position)&&resolved.positionSketch:resolved.positionSketch;
  fields.spatial={point,footprint,horizontalUncertaintyMetres:uncertainty,
    precision:point?sketch?'SKETCH':uncertainty!==null&&uncertainty<=10?'PRECISE':'APPROXIMATE':'UNKNOWN',
    evidenceIds:active.filter(r=>r.fact.field==='spatial_observation').map(r=>r.fact.revisionId).sort()};
  fields.stage=active.length?(input.established?'DEVELOPMENT_ADVANCED':'DEVELOPMENT_STARTED'):'ARCHIVED';
  const statedStage=active.filter(row=>row.fact.field==='development_stage').at(-1);
  if(statedStage)fields.stage=DevelopmentStageSchema.parse(statedStage.fact.value);
  // Every distinct statement a source makes under one label is kept, each its own "Label: text" paragraph, in reading
  // order. One text per label lost directions: Baía dos Náufragos's Esquina do Vento states two access paragraphs
  // (p. 1702 "Do topo da parede, descer pelas lajes…", p. 1704 "Para as vias 1 …") and only the last reached Rockexplorer
  // (sidecar-e7, 2026-11-22). A statement another one already contains is the same statement.
  const descriptions=new Map<string,string[]>();
  for(const {fact} of active){
    if(typeof fact.value!=='string'||!fact.value.trim())continue;
    const label=({access:'Access',hazard:'Hazards',history:'History',approach:'Approach',restrictions:'Restrictions',
      source_description:'Description',source_access:'Access',source_hazard:'Hazards',source_notes:'Notes'} as Record<string,string>)[fact.field];
    if(label&&!mapDirectionLabel(fact.value)&&!mapParaphrase(fact.value)&&!placeDistanceLabel(fact.value,input.isPlaceName))
      descriptions.set(label,keepStatement(descriptions.get(label)??[],fact.value.trim()));
  }
  fields.description=[resolved.description,...[...descriptions].flatMap(([label,texts])=>texts.map(text=>label+': '+text))].filter(Boolean).join('\n\n');
  if(fields.kind==='PROBLEM')fields.printedLabel=resolved.label&&resolved.label.length<=24?resolved.label:null;
  fields.grade=isClimb(fields.kind)&&resolved.grade?{system:'UNSPECIFIED',value:resolved.grade}:null;
  // A grade the reading itself calls unclear is not shown until someone reviews it.
  // A grade the source gives as alternatives ("III ou IV") is the range low/high, ordered by the lower grade (user 11-10);
  // alternatives that are not comparable Font grades leave the problem ungraded and raise a review finding.
  const alternatives=fields.kind==='PROBLEM'&&!fields.grade?active.filter(r=>r.fact.field==='grade'&&(r.fact.value as {type?:string})?.type==='source_alternatives').at(-1):undefined;
  const offered=alternatives?((alternatives.fact.value as {alternatives?:{value?:unknown}[]}).alternatives??[]).map(a=>a.value).filter((v):v is string=>typeof v==='string'):[];
  const range=offered.length?gradeRange(offered):undefined;
  if(range)fields.grade={system:'Font',value:range};
  const unclearAlternatives=offered.length&&!range?[{kind:'unclear' as const,printed:offered.join(' ou ').slice(0,2000),page:null,entryGrade:null}]:[];
  const gradeFindings=active.filter(r=>r.fact.field==='source_grade_finding').map(r=>GradeFinding.safeParse(r.fact.value).data)
    .filter((f):f is z.infer<typeof GradeFinding>=>Boolean(f));
  if(isClimb(fields.kind)&&(gradeFindings.length||unclearAlternatives.length)){
    fields.sourceGradeFindings=[...gradeFindings.map(f=>({kind:f.kind,printed:f.printed.slice(0,2000),page:f.page??null,entryGrade:f.entryGrade??null})),...unclearAlternatives];
    if(gradeFindings.some(f=>f.kind==='unclear'))fields.grade=null;
  }
  if(fields.grade){const system=scalar.filter(f=>f.operation==='upsert'&&f.field==='grade_system'&&typeof f.value==='string').at(-1)?.value;
    if(typeof system==='string'&&system.trim())fields.grade.system=system.trim();}
  if(isRopedClimb(fields.kind)){
    const stated=active.filter(r=>r.fact.field==='roped_climb').at(-1);
    fields.roped=stated?RopedClimbSchema.parse(stated.fact.value):emptyRopedClimb();
    // Each discipline a source states is its own claim ("multipitch" beside "trad"): the climb's styles are all
    // its current discipline claims together, never only the last one read (Cabo da Roca, 2026-11-12).
    if(!stated){const styles=[...new Set(active.filter(r=>r.fact.field==='climbing_discipline')
        .flatMap(r=>(r.fact.value as {disciplines?:unknown[]}|null)?.disciplines??[])
        .filter((s):s is string=>typeof s==='string'&&['sport','trad','mixed'].includes(s)))];
      if(styles.includes('mixed')||styles.includes('sport')&&styles.includes('trad'))fields.roped.protectionStyle='MIXED';
      else if(styles.length===1)fields.roped.protectionStyle=styles[0]!.toUpperCase() as 'SPORT'|'TRAD';}
    if(!stated){
      const literal=(field:string)=>{const value=scalar.filter(f=>f.operation==='upsert'&&f.field===field).at(-1)?.value;return typeof value==='string'?value.trim():'';};
      const style=literal('discipline').toLowerCase();
      if(['sport','trad','mixed'].includes(style))fields.roped.protectionStyle=style.toUpperCase() as 'SPORT'|'TRAD'|'MIXED';
      // A climb's printed height is its length; a source often heads the column Height or Altura (Cabo da Roca, 2026-11-12).
      // Elevation above sea level is a separate field and never a length.
      const length=/^(\d+(?:[.,]\d+)?)\s*(m|metres?|meters?|metros?|ft|feet)$/iu.exec(literal('length')||literal('height'));
      if(length){const metres=Number(length[1]!.replace(',','.'))*(/ft|feet/iu.test(length[2]!)?.3048:1);if(metres>0&&metres<=100000)fields.roped.lengthMetres=metres;}
      const bolts=literal('bolts');if(/^\d{1,4}$/u.test(bolts))fields.roped.boltCount=Number(bolts);
      fields.roped.gearNotes=[literal('gear'),literal('protection')].filter(Boolean).join('\n').slice(0,10000);
      // Opening or equipping is not evidence of a first ascent. Their source
      // statements are retained separately in structured history below.
      fields.roped.firstAscent=literal('first_ascent').slice(0,2000);
      fields.roped.aidGrade=literal('aid_grade').slice(0,100)||null;
      fields.roped.seriousness=literal('seriousness').slice(0,2000)||null;
      const obligatory=literal('obligatory_grade');if(obligatory)fields.roped.obligatoryGrade={system:literal('grade_system')||'UNSPECIFIED',value:obligatory.slice(0,100)};
    }
    const alternatives=active.filter(r=>r.fact.field==='grade'&&(r.fact.value as {type?:string})?.type==='source_alternatives').at(-1);
    if(alternatives&&!fields.grade&&!gradeFindings.some(f=>f.kind==='unclear')){const values=((alternatives.fact.value as {alternatives?:{value?:unknown}[]}).alternatives??[])
      .map(a=>a.value).filter((v):v is string=>typeof v==='string');
      const system=scalar.filter(f=>f.operation==='upsert'&&f.field==='grade_system'&&typeof f.value==='string').at(-1)?.value;
      if(values.length===2)fields.grade={system:typeof system==='string'?system:'UNSPECIFIED',value:values.join('/')};}
    if(fields.kind==='ROUTE')fields.route=emptyRouteStructure();
    else fields.pitch={schemaVersion:1,startBelayId:null,endBelayId:null};
  }
  if(fields.kind==='CLIFF'){const stated=active.filter(r=>r.fact.field==='cliff_details').at(-1);
    if(stated)fields.cliff=CliffDetailsSchema.parse(stated.fact.value);}
  const information=sourceRecordInformation(fields.kind,active,input.sourceId);
  if(information)fields.information=information;
  const characteristics=new Map<string,RecordFields['characteristics'][number]>();
  // Rock type can describe a physical rock or group; quality remains a climb
  // rating. Only exact printed taxonomy names and explicit ratings are parsed.
  // A typed characteristic or reviewed edit of the same key wins.
  const printed=(field:string)=>{const value=scalar.filter(f=>f.operation==='upsert'&&f.field===field).at(-1)?.value;return typeof value==='string'?value:'';};
  const quality=climbingCharacteristicAppliesTo('QUALITY',fields.kind)?qualityFromPrinted(printed('quality')):undefined;
  const rock=climbingCharacteristicAppliesTo('ROCK_TYPE',fields.kind)?rockTypeFromPrinted(printed('rock_type')):undefined;
  if(quality)characteristics.set('QUALITY',{key:'QUALITY',valueSchemaVersion:1,value:quality});
  if(rock)characteristics.set('ROCK_TYPE',{key:'ROCK_TYPE',valueSchemaVersion:1,value:rock});
  for(const row of active){
    const {fact}=row;
    const narrative=narrativeCharacteristic(row,input.sourceId,input.resolveRelatedProblem);
    if(narrative)characteristics.set(narrative.key,mergeCharacteristic(characteristics.get(narrative.key),narrative));
    if(fact.field==='characteristic'){
      const canonical=sourceCharacteristic(fact.value,row,input.sourceId,input.resolveRelatedProblem);
      characteristics.set(canonical.key,mergeCharacteristic(characteristics.get(canonical.key),canonical));
    }else if(fact.field==='source_name_note'){
      // A note printed after a problem's name ("CS", "(trav)") that names a characteristic becomes that characteristic;
      // notes of no characteristic ("Desc.", unknown) stay evidence only. User decision 2026-11-10.
      const note=NameNote.safeParse(fact.value);
      if(note.success&&note.data.characteristic&&input.kind==='PROBLEM')
        characteristics.set(note.data.characteristic,{key:note.data.characteristic,valueSchemaVersion:1,value:{}});
    }else if(fact.field.startsWith('characteristic:')){
      // The old reviewed-development envelope retained the editor row. It is a
      // compatibility transport for the same shared value, not a second rule.
      const stored=fact.value as Record<string,unknown>;
      const claim=CharacteristicMutationValueSchema.parse({key:stored.key,valueSchemaVersion:stored.valueSchemaVersion,value:stored.payload});
      if(fact.field!=='characteristic:'+claim.key)throw Error('Reviewed characteristic identity mismatch');
      const bound='observations' in claim.value?CharacteristicMutationValueSchema.parse({...claim,
        value:{observations:claim.value.observations.map(value=>bindSourceObservation(value,row,input.sourceId))}}):claim;
      characteristics.set(bound.key,mergeCharacteristic(characteristics.get(bound.key),bound));
    }
  }
  fields.characteristics=[...characteristics.values()].sort((a,b)=>a.key.localeCompare(b.key));
  if(input.dropInapplicableCharacteristics)fields.characteristics=fields.characteristics.filter(c=>climbingCharacteristicAppliesTo(c.key,fields.kind));
  assertClimbingCharacteristics(fields.kind,fields.characteristics);
  const boulderingArea=['AREA','SECTOR'].includes(input.kind)&&active.some(({fact})=>fact.field==='climbing_discipline'&&!fact.uncertain&&
    !fact.derivation.scannerDerived&&fact.derivation.origin!=='SCANNER'&&(fact.value as {disciplines:string[]}).disciplines.includes('bouldering'));
  // Whereabouts say which place a sector is in, not where anything is: they are drawn, never counted as evidence.
  fields.establishment=active.filter(r=>input.kind!=='PARKING'&&r.fact.field==='spatial_observation'&&
    !((r.fact.value as {normalization?:{warnings?:string[]}})?.normalization?.warnings??[]).includes('whereabouts_only')).map(({fact,receivedAt})=>{
    const spatial=SourceSpatialObservationV1Schema.parse(fact.value),geometry=spatial.normalized?.geometry;
    const containingArea=spatial.extent??(geometry?.type==='Polygon'?geometry:null);
    return {id:fact.revisionId,origin:fact.derivation.origin==='SCANNER'?'SCANNER' as const:fact.derivation.origin==='FIELD'?'FIELD' as const:'SOURCE' as const,
      independent:['subject_position','area_reference','boundary'].includes(spatial.role)&&fact.derivation.origin!=='SCANNER'&&!fact.derivation.scannerDerived,
      scannerDerived:fact.derivation.scannerDerived,uncertain:fact.uncertain,withdrawn:false,presence:'PRESENT' as const,
      position:geometry?.type==='Point'?geometry:null,horizontalUncertaintyMetres:spatial.positionalUncertainty?.horizontalMetres??null,
      containingArea,...(boulderingArea&&containingArea?{boulderingPresence:'AT_LEAST_ONE' as const}:{}),confidenceLevel:spatial.positionalUncertainty?.confidenceLevel??null,
      citationId:fact.observationId,revision:new Date(receivedAt).getTime()};
  }).sort((a,b)=>a.id.localeCompare(b.id));
  return {key:input.key,revision:Math.max(1,...rows.map(r=>r.sequence)),withdrawn:!active.length,
    fields:RecordFieldsSchema.parse(fields),claimIds:rows.map(r=>r.fact.revisionId)};
}
