import {AdditionalCharacteristicKeySchema} from '@batestinha/rockexplorer/climbing/characteristic-details';
import {CharacteristicMutationValueSchema,type CharacteristicMutationValue} from '@batestinha/rockexplorer/climbing/characteristics';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import {SourceCharacteristicClaimSchema} from '@batestinha/rockexplorer/climbing/source-claims';
import {bindSourceObservation,sourceObservationTexts} from './source-information.js';
import type {CurrentSourceFact} from './source-record.js';

/** Field spelling is derived from the shared vocabulary. A statement classified
 * as a characteristic remains narrative unless the reviewed claim supplied a
 * structured value. There is no inference of stars, safety or body height. */
const narrativeKeys=new Map(AdditionalCharacteristicKeySchema.options.map(key=>[key.toLowerCase(),key]));
export type ResolveRelatedProblem=(sourceSubjectId:string)=>string|undefined;

export function sourceCharacteristic(value:unknown,row:CurrentSourceFact,sourceId:string,resolve?:ResolveRelatedProblem):CharacteristicMutationValue{
  const {schemaVersion:_schema,evidence:_evidence,...claim}=SourceCharacteristicClaimSchema.parse(value);
  if(!('observations' in claim.value))return CharacteristicMutationValueSchema.parse(claim);
  const observations=claim.value.observations.map(observation=>{
    if('relatedSourceSubjectId' in observation){
      const {relatedSourceSubjectId,...stated}=observation;
      const related=typeof relatedSourceSubjectId==='string'?resolve?.(relatedSourceSubjectId):undefined;
      return {...bindSourceObservation(stated,row,sourceId),...(related?{relatedClimbId:related}:{})};
    }
    return bindSourceObservation(observation,row,sourceId);
  });
  return CharacteristicMutationValueSchema.parse({...claim,value:{...claim.value,observations}});
}

export function narrativeCharacteristic(row:CurrentSourceFact,sourceId:string,resolve?:ResolveRelatedProblem):CharacteristicMutationValue|undefined{
  const field=row.fact.field.replace(/^source_/u,''),key=narrativeKeys.get(field);
  if(!key)return undefined;
  const raw=row.fact.value;
  const reference=(key==='START_POSITION'||key==='FINISH_RULE')&&raw&&typeof raw==='object'&&'text' in raw&&typeof raw.text==='string'?raw:undefined;
  const observations=reference?[reference]:sourceObservationTexts(raw).map(text=>({text}));
  // An explicitly unresolved reading with no proposed value records a
  // decision in the evidence ledger. It asserts no characteristic to publish.
  if(!observations.length&&row.fact.uncertain&&raw&&typeof raw==='object'&&
      'type' in raw&&raw.type==='source_alternatives'&&'value' in raw&&raw.value===null&&
      'alternatives' in raw&&Array.isArray(raw.alternatives)&&raw.alternatives.length===0&&
      'explanation' in raw&&typeof raw.explanation==='string'&&raw.explanation.trim())return undefined;
  if(!observations.length)throw Error('Qualified characteristic requires a source statement: '+key);
  return sourceCharacteristic({schemaVersion:1,key,valueSchemaVersion:1,value:{observations},evidence:'Retained source observation'},row,sourceId,resolve);
}

/** Repeated observations of a new characteristic are not competing scalar
 * slots. Keep distinct qualifications and disagreements, bounded by the shared
 * schema. Legacy scalar characteristics retain their existing resolution. */
export function mergeCharacteristic(previous:CharacteristicMutationValue|undefined,next:CharacteristicMutationValue):CharacteristicMutationValue{
  if(previous?.key!==next.key||!('observations' in previous.value)||!('observations' in next.value))return next;
  const observations=[...new Map([...previous.value.observations,...next.value.observations].map(value=>[canonicalValue(value),value])).values()];
  return CharacteristicMutationValueSchema.parse({...next,value:{...next.value,observations}});
}
