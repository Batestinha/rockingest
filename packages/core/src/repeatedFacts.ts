import type {FactWorkspace,ReviewFact,SourceFactSubject} from "./processing.js";

/**
 * A guidebook states the same thing in several places (Cabo: 4,354 of 18,585
 * facts repeat a subject, field and value already extracted elsewhere). Review
 * them once: the copy on the earliest page represents the others, which stay
 * stored with their own hashes and evidence and receive the same decision.
 * Copies are only merged while they share the same decision state, so an
 * earlier decision is never extended to a copy without one.
 */
const canonical=(value:unknown):string=>typeof value==="string"?value.normalize("NFKC").replace(/\s+/gu," ").trim():
  Array.isArray(value)?`[${value.map(canonical).join(",")}]`:value&&typeof value==="object"?
    `{${Object.keys(value).sort().map(key=>`${JSON.stringify(key)}:${canonical((value as Record<string,unknown>)[key])}`).join(",")}}`:JSON.stringify(value);

export function repeatKey(subject:SourceFactSubject,fact:ReviewFact):string{
  return JSON.stringify([subject.key,fact.field,canonical(fact.value),Boolean(fact.uncertain),fact.decision,fact.ready,Boolean(fact.removed)]);
}

export function collapseRepeatedFacts(workspace:FactWorkspace):FactWorkspace{
  const order=new Map(workspace.pages.map(page=>[page.id,page.reviewOrder??page.pageNumber]));
  const position=(fact:ReviewFact)=>Math.min(...(fact.reviewPageIds?.length?fact.reviewPageIds:[fact.citation.pageId]).map(id=>order.get(id)??Number.MAX_SAFE_INTEGER));
  let changed=false;
  const subjects=workspace.subjects.map(subject=>{
    const buckets=new Map<string,ReviewFact[]>();
    for(const fact of subject.facts){const key=repeatKey(subject,fact);const bucket=buckets.get(key);if(bucket)bucket.push(fact);else buckets.set(key,[fact]);}
    if(buckets.size===subject.facts.length)return subject;
    changed=true;
    const facts:ReviewFact[]=[];
    for(const fact of subject.facts){
      const bucket=buckets.get(repeatKey(subject,fact))!;
      const representative=bucket.reduce((best,item)=>position(item)<position(best)?item:best);
      if(representative!==fact)continue;
      if(bucket.length===1){facts.push(fact);continue;}
      const copies=bucket.filter(item=>item!==fact);
      // The item keeps its own evidence; the copies' pages are only listed, so the
      // source view does not fan out over every place a name is repeated.
      const own=new Set(fact.reviewPageIds??[fact.citation.pageId]);
      facts.push({...fact,repeatedFactKeys:copies.map(item=>item.key),
        repeatedPageIds:[...new Set(copies.flatMap(item=>item.reviewPageIds?.length?item.reviewPageIds:[item.citation.pageId]))].filter(id=>!own.has(id))
          .sort((a,b)=>(order.get(a)??0)-(order.get(b)??0))});
    }
    return {...subject,facts};
  });
  return changed?{...workspace,subjects}:workspace;
}

/** Every stored fact a review item stands for, in decision order. */
export function coveredFacts(workspace:FactWorkspace,fact:ReviewFact):ReviewFact[]{
  if(!fact.repeatedFactKeys?.length)return [fact];
  const wanted=new Set(fact.repeatedFactKeys);
  return [fact,...workspace.subjects.flatMap(subject=>subject.facts.filter(item=>wanted.has(item.key)))];
}
