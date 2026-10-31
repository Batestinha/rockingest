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
/** A review page: its own facts in `subjects`; in a guidebook, facts that cite the page
 * only as supporting evidence (their main citation is another guidebook page) in `supporting`. */
export function reviewPageGroups(workspace:FactWorkspace):{key:string;title?:string;pageIds:string[];pageNumbers:number[];subjects:SourceFactSubject[];supporting?:SourceFactSubject[]}[]{
  if(workspace.subjects.some(subject=>subject.parentKey!==undefined)){
    // Index membership once. Scanning every fact for every guidebook page made
    // large sources spend seconds on the main thread after each evidence load.
    const explicit=Boolean(workspace.reviewGroups?.length);
    const pages=new Map(workspace.pages.map(page=>[page.id,page]));
    const definitions=explicit?[...workspace.reviewGroups!].sort((a,b)=>a.order-b.order):
      [...workspace.pages].sort((a,b)=>a.pageNumber-b.pageNumber).map(page=>({key:page.id,pageIds:[page.id],title:undefined}));
    const memberships=new Map<string,number[]>();
    definitions.forEach((group,index)=>group.pageIds.forEach(id=>memberships.set(id,[...memberships.get(id)??[],index])));
    // A guidebook group is one constructed page: its own page leads pageIds and the
    // engine appends every page cited by subjects anchored there. Membership through
    // those appended pages put most Cabo facts on several unrelated pages ("welcome"
    // showed 2,895 facts while 5 cite it), so a fact joins the groups whose own page
    // it cites. A fact citing no group's own page keeps the broader membership.
    const book=explicit&&workspace.subjects.some(subject=>subject.facts.some(fact=>fact.reviewPageIds!==undefined));
    const home=new Map<string,number[]>();
    if(book)definitions.forEach((group,index)=>{const id=group.pageIds[0];if(id)home.set(id,[...home.get(id)??[],index]);});
    const buckets=definitions.map(()=>new Map<string,SourceFactSubject>());
    // A guidebook fact whose main citation is another constructed page appears here
    // only as supporting evidence (Cabo's ethics legend: ~420 route facts, 6 its own).
    const supportBuckets=definitions.map(()=>new Map<string,SourceFactSubject>());
    const byKey=new Map(workspace.subjects.map((subject,index)=>[subject.key,{subject,index}]));
    const add=(bucket:Map<string,SourceFactSubject>,subject:SourceFactSubject,fact:SourceFactSubject['facts'][number])=>{
      let entry=bucket.get(subject.key);if(!entry){entry={...subject,facts:[]};bucket.set(subject.key,entry);}entry.facts.push(fact);};
    for(const subject of workspace.subjects)for(const fact of subject.facts){
      const ids=explicit?(fact.reviewPageIds??[fact.citation.pageId]):[fact.citation.pageId];
      const own=book?ids.flatMap(id=>home.get(id)??[]):[];
      const indices=new Set(own.length?own:ids.flatMap(id=>memberships.get(id)??[]));
      const main=book&&own.length&&home.has(fact.citation.pageId)?new Set(home.get(fact.citation.pageId)):undefined;
      for(const index of indices)add(main&&!main.has(index)?supportBuckets[index]!:buckets[index]!,subject,fact);
    }
    const withAncestors=(bucket:Map<string,SourceFactSubject>)=>{
      for(const subject of [...bucket.values()]){let key=subject.parentKey;const visited=new Set<string>();
        while(key&&!visited.has(key)){visited.add(key);const parent=byKey.get(key)?.subject;if(!parent)break;
          if(!bucket.has(key))bucket.set(key,{...parent,facts:[]});key=parent.parentKey;}}
      return [...bucket.values()].sort((a,b)=>byKey.get(a.key)!.index-byKey.get(b.key)!.index);
    };
    return definitions.map((group,index)=>{
      const subjects=withAncestors(buckets[index]!);
      const supporting=supportBuckets[index]!.size?withAncestors(supportBuckets[index]!):[];
      const context=[...subjects,...supporting].flatMap(subject=>subject.facts.flatMap(fact=>(fact.evidencePageIds??[fact.citation.pageId,...fact.supportingCitations?.map(cite=>cite.pageId)??[]])));
      const base=book&&group.pageIds[0]?[group.pageIds[0]]:group.pageIds;
      return {key:group.key,...(group.title?{title:group.title}:{}),pageIds:[...new Set([...base,...context])],
        pageNumbers:base.map(id=>{const page=pages.get(id);return explicit?(page?.reviewOrder??page?.pageNumber):page?.pageNumber;})
          .filter((number):number is number=>number!==undefined),subjects,...(book?{supporting}:{})};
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
