import {createHash} from 'node:crypto';
import {RecordInformationSchema,INFORMATION_FIELDS,assertRecordInformation,informationAppliesTo,type RecordInformation} from '@batestinha/rockexplorer/climbing/record-information';
import {canonicalValue} from '@batestinha/rockexplorer/climbing/record-state';
import type {CurrentSourceFact} from './source-record.js';

/** Qualifications and alternative source readings remain separate observations.
 * Ingestion time is deliberately not an observation date. */
export function sourceObservationTexts(value:unknown):string[]{
  if(typeof value==='string')return value.trim()?[value.trim()]:[];
  if(!value||typeof value!=='object'||(value as {type?:unknown}).type!=='source_alternatives')return [];
  const offered=value as {value?:unknown;alternatives?:{value?:unknown}[];explanation?:unknown};
  const texts=[offered.value,...(Array.isArray(offered.alternatives)?offered.alternatives:[]).map(item=>item?.value)]
    .filter((text):text is string=>typeof text==='string'&&Boolean(text.trim()));
  return [...new Set(texts.map(text=>['Possible source reading: '+text.trim(),typeof offered.explanation==='string'?offered.explanation.trim():''].filter(Boolean).join('\n\n')))];
}

export function bindSourceObservation<T extends {text:string;sourceId?:string|undefined;evidenceIds?:string[]|undefined}>(value:T,row:CurrentSourceFact,sourceId:string):T{
  return {...value,sourceId:value.sourceId??sourceId,evidenceIds:value.evidenceIds??[row.fact.revisionId]};
}

const entryId=(sourceId:string,row:CurrentSourceFact,field:string,id:string)=>'source-information:'+createHash('sha256')
  .update(canonicalValue([sourceId,row.fact.sourceSubjectId,row.fact.observationId,field,id])).digest('hex');
const HISTORY_FIELDS={first_ascent:'FIRST_ASCENT',first_free_ascent:'FIRST_FREE_ASCENT',opened_by:'OPENED',opened_at:'OPENED',
  equipped_by:'EQUIPPED',equipped_at:'EQUIPPED',rebolted_by:'REBOLTED',rebolted_at:'REBOLTED'} as const;
const ACCESS_FIELDS={closure:'CLOSURE',capacity_limit:'CAPACITY_LIMIT',permission:'PERMISSION',site_practice:'SITE_PRACTICE'} as const;
const DESCENT_FIELDS={descent:null,downclimb:'DOWNCLIMB',rappel:'RAPPEL',lower_off:'LOWER_OFF'} as const;

/** Typed Raw Facts use the owner's schema. Older explicitly named source fields
 * keep their text, without guessing dates, equipment condition or numeric limits.
 * Entry IDs are namespaced by the stable source observation, not its revision. */
export function sourceRecordInformation(kind:string,rows:readonly CurrentSourceFact[],sourceId:string):RecordInformation|undefined{
  const entries=Object.fromEntries(INFORMATION_FIELDS.map(field=>[field,new Map<string,unknown>()])) as Record<typeof INFORMATION_FIELDS[number],Map<string,unknown>>;
  for(const row of rows){
    const {fact}=row;
    if(fact.operation!=='upsert')continue;
    if(fact.field==='record_information'){
      const value=RecordInformationSchema.parse(fact.value);assertRecordInformation(kind,value);
      for(const entry of value.gradeReadings??[]){
        const key=canonicalValue([sourceId,fact.sourceSubjectId,entry.kind,entry.text]);
        const id='source-grade:'+createHash('sha256').update(key).digest('hex');
        const readings=entries.gradeReadings as Map<string,NonNullable<RecordInformation['gradeReadings']>[number]>;
        const previous=readings.get(id);
        const evidenceIds=[...new Set([...(previous?.evidenceIds??[]),fact.revisionId])].sort().slice(0,64);
        readings.set(id,{...entry,id,sourceId,evidenceIds});
      }
      for(const field of INFORMATION_FIELDS)for(const entry of value[field]??[]){
        if(field==='gradeReadings')continue;
        const problemEquipment=kind==='PROBLEM'&&field==='equipment';
        if(problemEquipment&&fact.uncertain)continue;
        const id=entryId(sourceId,row,field,entry.id);
        const bound=field==='classifications'||problemEquipment?{...entry,sourceId,evidenceIds:[fact.revisionId]}:bindSourceObservation(entry,row,sourceId);
        entries[field].set(id,{...bound,id});
      }
      continue;
    }
    const field=fact.field.startsWith('source_')?fact.field.slice('source_'.length):fact.field;
    if(!Object.hasOwn(HISTORY_FIELDS,field)&&!Object.hasOwn(ACCESS_FIELDS,field)&&!Object.hasOwn(DESCENT_FIELDS,field)&&field!=='equipment_condition')continue;
    if(kind==='PROBLEM'&&field==='equipment_condition'&&
      (fact.uncertain||typeof fact.value!=='string'||fact.value.trim().length>4000))continue;
    for(const [index,text] of sourceObservationTexts(fact.value).entries()){
      const basis=bindSourceObservation({text},row,sourceId);
      const history=HISTORY_FIELDS[field as keyof typeof HISTORY_FIELDS];
      if(history&&informationAppliesTo('history',kind)){
        const id=entryId(sourceId,row,'history',String(index));
        // A date-only table cell stays an approximate printed date when it is
        // not a full date. It never acquires an invented month or day.
        const dateText=field.endsWith('_at')&&text.length<=240?text:undefined;
        entries.history.set(id,{...basis,id,kind:history,...(dateText?{dateText}:{})});
      }
      const access=ACCESS_FIELDS[field as keyof typeof ACCESS_FIELDS];
      if(access&&informationAppliesTo('accessRules',kind)){
        const id=entryId(sourceId,row,'accessRules',String(index));entries.accessRules.set(id,{...basis,id,kind:access});
      }
      const descent=DESCENT_FIELDS[field as keyof typeof DESCENT_FIELDS];
      if(Object.hasOwn(DESCENT_FIELDS,field)&&informationAppliesTo('descents',kind)){
        const id=entryId(sourceId,row,'descents',String(index));entries.descents.set(id,{...basis,id,...(descent?{kind:descent}:{})});
      }
      if(field==='equipment_condition'&&informationAppliesTo('equipment',kind)){
        const id=entryId(sourceId,row,'equipment',String(index));entries.equipment.set(id,{...basis,id});
      }
    }
  }
  const present=INFORMATION_FIELDS.filter(field=>entries[field].size);
  if(!present.length)return undefined;
  return RecordInformationSchema.parse({schemaVersion:1,...Object.fromEntries(present.map(field=>[field,[...entries[field].values()]]))});
}
