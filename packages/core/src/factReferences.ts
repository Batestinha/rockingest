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
  const fact=subject.facts.find(item=>item.field===column.field);
  return fact?{subject,facts:[fact],field:column.field}:null;
}
export function reviewPageGroups(workspace:FactWorkspace):{key:string;title?:string;pageIds:string[];pageNumbers:number[];subjects:SourceFactSubject[]}[]{
  if(workspace.reviewGroups?.length){
    // Web groups have exact membership. A translation citation must never join
    // every intervening capture page as a printed PDF span would.
    const groups=workspace.reviewGroups.map(group=>({...group,pageNumbers:group.pageIds.map(id=>workspace.pages.find(p=>p.id===id)?.pageNumber).filter((n):n is number=>n!==undefined),
      subjects:workspace.subjects.filter(s=>s.groupKey===group.key)}));
    const unmatched=workspace.subjects.filter(s=>!groups.some(g=>g.subjects.includes(s)));
    if(unmatched.length)groups.push({key:'unlocated',title:'Unlocated evidence',order:groups.length,pageIds:[],pageNumbers:[],subjects:unmatched});
    return groups;
  }
  const pages=[...workspace.pages].sort((a,b)=>a.pageNumber-b.pageNumber);
  const indices=new Map(pages.map((page,index)=>[page.id,index]));
  const joins=new Set<number>();
  for(const subject of workspace.subjects){
    const cited=[...new Set(subject.facts.flatMap(fact=>fact.sourceLocations?.length?fact.sourceLocations:[{pageId:fact.citation.pageId}]).map(location=>indices.get(location.pageId))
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
    const ids=new Set(subject.facts.flatMap(fact=>(fact.sourceLocations?.length?fact.sourceLocations:[{pageId:fact.citation.pageId}]).map(location=>location.pageId)));
    const group=groups.find(item=>item.pageIds.some(id=>ids.has(id)));
    if(group)group.subjects.push(subject);else unmatched.push(subject);
  }
  if(unmatched.length)groups.push({key:'unlocated',pageIds:[],pageNumbers:[],subjects:unmatched});
  return groups;
}
