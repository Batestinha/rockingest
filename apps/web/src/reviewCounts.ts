import {withSubjectAncestors,type ReviewFact,type SourceFactSubject} from '@topomare/rockingest-core';
import {rowFields,subjectTitle,valueText} from './factReviewPresentation.js';

export const needsFactReview=(fact:ReviewFact)=>fact.ready&&['pending','corrected'].includes(fact.decision);

export function reviewCounts(subjects:SourceFactSubject[]){
  return {
    facts:subjects.reduce((total,subject)=>total+subject.facts.length,0),
    subjects:subjects.filter(subject=>subject.facts.length>0).length,
    readyFacts:subjects.reduce((total,subject)=>total+subject.facts.filter(needsFactReview).length,0),
    readySubjects:subjects.filter(subject=>subject.facts.some(needsFactReview)).length,
    context:subjects.filter(subject=>subject.facts.length===0).length,
  };
}

export function filterReviewSubjects(subjects:SourceFactSubject[],filters:{section:string;information:string;query:string;needsReview:boolean}){
  const query=filters.query.trim().toLowerCase();
  const matching=subjects.map(subject=>({...subject,facts:subject.facts.filter(fact=>
    (filters.information==='all'||fact.field===filters.information)&&(!filters.needsReview||needsFactReview(fact)))}))
    .filter(subject=>subject.facts.length>0&&(filters.section==='all'||subject.section===filters.section)&&
      (!query||`${subject.rowNumber} ${subjectTitle(subject)} ${subject.kind} ${subject.facts.map(fact=>valueText(fact.value)).join(' ')}`.toLowerCase().includes(query)));
  const byKey=new Map(matching.map(subject=>[subject.key,subject]));
  // A parent retained only for context must not reintroduce filtered facts into
  // the count or the page's bulk selection.
  return withSubjectAncestors(matching,subjects.map(subject=>byKey.get(subject.key)??{...subject,facts:[]}));
}

export function rowIdentity(subject:SourceFactSubject){
  const title=subjectTitle(subject);
  return subject.facts.find(fact=>['name','heading','label'].includes(fact.field)&&String(fact.value)===title&&fact.ready&&!fact.uncertain&&!fact.removed&&
    !Object.hasOwn(fact,'previousValue')&&!fact.verificationNote&&['pending','approved'].includes(fact.decision));
}

export const secondaryFacts=(subject:SourceFactSubject)=>rowFields(subject).secondary.filter(fact=>fact!==rowIdentity(subject));
export const collapsedFactCount=(subjects:SourceFactSubject[],expanded:Set<string>)=>subjects.reduce((total,subject)=>
  total+(expanded.has(subject.key)?0:secondaryFacts(subject).length),0);
