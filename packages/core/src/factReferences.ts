import type {FactWorkspace,SourceFactSubject,ReviewFact} from './processing.js';

export function columnLetter(index:number):string {
  let value=index+1,result='';
  while(value>0){value--;result=String.fromCharCode(97+value%26)+result;value=Math.floor(value/26);}
  return result;
}
export function promptMentions(prompt:string):string[]{
  return [...new Set([...prompt.matchAll(/(?<![\p{L}\p{N}_@])@([1-9][0-9]*[a-z]*)(?![\p{L}\p{N}_])/giu)]
    .map(match=>`@${match[1]!.toLowerCase()}`))];
}
export function factReference(workspace:FactWorkspace,token:string):{subject:SourceFactSubject;facts:ReviewFact[];field:string|null}|null{
  const match=/^@([1-9][0-9]*)([a-z]*)$/u.exec(token.toLowerCase());if(!match)return null;
  const subject=workspace.subjects.find(row=>row.rowNumber===Number(match[1]));if(!subject)return null;
  if(!match[2])return {subject,facts:subject.facts,field:null};
  const column=workspace.columns?.find(item=>item.letter===match[2]);if(!column)return null;
  if(column.field==='$subject')return {subject,facts:[],field:'$subject'};
  const facts=subject.facts.filter(item=>item.field===column.field);
  return facts.length?{subject,facts,field:column.field}:null;
}
export function withSubjectAncestors(subjects:SourceFactSubject[],all:SourceFactSubject[]):SourceFactSubject[]{
  const included=new Set(subjects.map(subject=>subject.key)),byKey=new Map(all.map(subject=>[subject.key,subject]));
  for(const subject of subjects){
    let key=subject.parentKey;const visited=new Set<string>();
    while(key&&!visited.has(key)){
      visited.add(key);const parent=byKey.get(key);if(!parent)break;
      included.add(key);key=parent.parentKey;
    }
  }
  return all.filter(subject=>included.has(subject.key));
}
export function reviewPageGroups(workspace:FactWorkspace):{key:string;title?:string;pageIds:string[];pageNumbers:number[];subjects:SourceFactSubject[]}[]{
  if(workspace.subjects.some(subject=>subject.parentKey!==undefined)){
    if(workspace.reviewGroups?.length){
      // A constructed website page owns its text and captured image components.
      // Keep its membership explicit instead of flattening it back into assets.
      return [...workspace.reviewGroups].sort((a,b)=>a.order-b.order).map(group=>{
        const ids=new Set(group.pageIds);
        const pageSubjects=workspace.subjects.map(subject=>({...subject,facts:subject.facts.filter(fact=>
          (fact.reviewPageIds??[fact.citation.pageId]).some(id=>ids.has(id)))}));
        const subjects=withSubjectAncestors(pageSubjects.filter(subject=>subject.facts.length>0),pageSubjects);
        const context=subjects.flatMap(subject=>subject.facts.flatMap(fact=>[fact.citation.pageId,...fact.supportingCitations?.map(cite=>cite.pageId)??[]]));
        return {key:group.key,title:group.title,pageIds:[...new Set([...group.pageIds,...context])],
          pageNumbers:group.pageIds.map(id=>{const p=workspace.pages.find(p=>p.id===id);return p?.reviewOrder??p?.pageNumber;}).filter((n):n is number=>n!==undefined),subjects};
      });
    }
    // An overview can refer to climbs detailed much later in the guide. Keep
    // those pages separate, with only this page's facts and ancestor context.
    return [...workspace.pages].sort((a,b)=>a.pageNumber-b.pageNumber).map(page=>{
      const pageSubjects=workspace.subjects.map(subject=>({...subject,facts:subject.facts.filter(fact=>fact.citation.pageId===page.id)}));
      const subjects=withSubjectAncestors(pageSubjects.filter(subject=>subject.facts.length>0),pageSubjects);
      const context=subjects.flatMap(subject=>subject.facts.flatMap(fact=>fact.supportingCitations?.map(cite=>cite.pageId)??[]));
      const title=workspace.reviewGroups?.find(group=>group.key===page.id)?.title;
      return {key:page.id,...(title?{title}:{}),pageIds:[...new Set([page.id,...context])],pageNumbers:[page.pageNumber],subjects};
    });
  }
  const locations=(fact:ReviewFact)=>fact.field==='parent'||!fact.sourceLocations?.length?[{pageId:fact.citation.pageId}]:fact.sourceLocations;
  if(workspace.reviewGroups?.length){
    // Web groups have exact membership. A translation citation must never join
    // every intervening capture page as a printed PDF span would.
    const groups=workspace.reviewGroups.map(group=>({...group,pageNumbers:group.pageIds.map(id=>workspace.pages.find(p=>p.id===id)?.pageNumber).filter((n):n is number=>n!==undefined),
      subjects:withSubjectAncestors(workspace.subjects.filter(s=>s.groupKey===group.key),workspace.subjects)}));
    const unmatched=workspace.subjects.filter(s=>!groups.some(g=>g.subjects.includes(s)));
    if(unmatched.length)groups.push({key:'unlocated',title:'Unlocated evidence',order:groups.length,pageIds:[],pageNumbers:[],subjects:unmatched});
    for(const group of groups){
      const contextIds=group.subjects.flatMap(s=>s.facts.map(f=>f.citation.pageId));
      group.pageIds=[...new Set([...group.pageIds,...contextIds])];
    }
    return groups;
  }
  const pages=[...workspace.pages].sort((a,b)=>a.pageNumber-b.pageNumber);
  const indices=new Map(pages.map((page,index)=>[page.id,index]));
  const joins=new Set<number>();
  for(const subject of workspace.subjects){
    const cited=[...new Set(subject.facts.flatMap(locations).map(location=>indices.get(location.pageId))
      .filter((index):index is number=>index!==undefined))].sort((a,b)=>a-b);
    // Keep every cited page available with its row, including intervening
    // pages. Shared boundaries also merge overlapping spans transitively.
    if(cited.length>1)for(let index=cited[0]!;index<cited.at(-1)!;index++)joins.add(index);
  }
  const groups:ReturnType<typeof reviewPageGroups>=[];
  pages.forEach((page,index)=>{
    if(index&&joins.has(index-1)){const group=groups.at(-1)!;group.pageIds.push(page.id);group.pageNumbers.push(page.pageNumber);}
    else groups.push({key:page.id,pageIds:[page.id],pageNumbers:[page.pageNumber],subjects:[]});
  });
  const unmatched:SourceFactSubject[]=[];
  for(const subject of workspace.subjects){
    const ids=new Set(subject.facts.flatMap(fact=>locations(fact).map(location=>location.pageId)));
    const group=groups.find(item=>item.pageIds.some(id=>ids.has(id)));
    if(group)group.subjects.push(subject);else unmatched.push(subject);
  }
  if(unmatched.length)groups.push({key:'unlocated',pageIds:[],pageNumbers:[],subjects:unmatched});
  for(const group of groups){
    group.subjects=withSubjectAncestors(group.subjects,workspace.subjects);
    group.pageIds=[...new Set([...group.pageIds,...group.subjects.flatMap(s=>s.facts.map(f=>f.citation.pageId))])];
  }
  return groups;
}
