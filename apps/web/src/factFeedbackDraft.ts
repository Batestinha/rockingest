import {factReference,promptMentions,type FactWorkspace} from '@topomare/rockingest-core';

/** Explicitly refresh a stale draft without ever changing what its aliases name. */
export function refreshFeedbackDraft(previous:FactWorkspace,next:FactWorkspace,prompt:string,keys:string[]){
  if(previous.runId!==next.runId)throw new Error('The source version changed. Copy your instructions and review the new source before rejecting facts.');
  const aliases=new Map<string,string>();
  for(const token of promptMentions(prompt)){
    const old=factReference(previous,token),subject=next.subjects.find(row=>row.key===old?.subject.key);
    const column=old?.field?next.columns?.find(item=>item.field===old.field):null;
    if(!old||!subject?.rowNumber||(old.field&&!column)||
      (old.field&&old.field!=='$subject'&&!subject.facts.some(fact=>fact.field===old.field)))
      throw new Error(`${token} is no longer available. Keep the draft and revise that reference before refreshing.`);
    aliases.set(token,`@${subject.rowNumber}${column?.letter??''}`);
  }
  const previousFacts=new Map(previous.subjects.flatMap(row=>row.facts.map(fact=>[fact.key,fact] as const)));
  const unchanged=new Set(next.subjects.flatMap(row=>row.facts.filter(fact=>fact.ready&&['pending','corrected'].includes(fact.decision)&&
    fact.factSha256===previousFacts.get(fact.key)?.factSha256&&fact.citation.evidenceSha256===previousFacts.get(fact.key)?.citation.evidenceSha256).map(fact=>fact.key)));
  return {prompt:prompt.replace(/(?<![\p{L}\p{N}_@])@([1-9][0-9]*[a-z]*)(?![\p{L}\p{N}_])/giu,token=>aliases.get(token.toLowerCase())??token),
    keys:keys.filter(key=>unchanged.has(key))};
}
