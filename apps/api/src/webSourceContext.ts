import {parse,type DefaultTreeAdapterTypes} from 'parse5';
import {evidenceHash} from './evidenceReviewStore.js';
import type {TopoPage} from './topoRecords.js';

export const WEB_REVIEW_RECIPE='web-semantic-review-v1';
type Row=Record<string,any>;
export type CapturedLink={url:string;label:string;scopeHeading?:string};
export type WebPageContext={pageId:string;familyKey:string;groupKey:string;title:string;language:string;
  role:'overview'|'details'|'continuation'|'context'|'index';order:number;areaName:string;links:CapturedLink[]};
export type WebSourceContext={schemaVersion:1;recipe:string;sha256:string;
  pages:WebPageContext[];groups:{key:string;title:string;pageIds:string[];order:number}[];
  issues:{code:string;pageId:string;message:string}[]};
const obj=(v:unknown):Row=>v&&typeof v==='object'&&!Array.isArray(v)?v as Row:{};
const arr=(v:unknown):Row[]=>Array.isArray(v)?v.map(obj):[];
export const displayText=(v:unknown)=>String(v??'').normalize('NFC').replace(/[\s\u200b]+/gu,' ').trim();
const norm=(v:unknown)=>displayText(v).normalize('NFD').replace(/\p{M}/gu,'').toLowerCase();
function url(v:unknown,base?:string):string{try{const u=new URL(String(v),base);if(!['https:','http:'].includes(u.protocol))return '';u.hash='';return u.href;}catch{return '';}}

/** Only retained, hash-checked HTML is supplied by the storage caller. */
export function capturedContentLinks(html:string,base:string):CapturedLink[]{
  const result:CapturedLink[]=[],tree=parse(html);
  const children=(n:DefaultTreeAdapterTypes.Node)=>'childNodes'in n?n.childNodes:[];
  const content=(n:DefaultTreeAdapterTypes.Node):string=>n.nodeName==='#text'?(n as DefaultTreeAdapterTypes.TextNode).value:
    children(n).map(content).join(' ');
  let main:DefaultTreeAdapterTypes.Node|undefined;
  const locate=(n:DefaultTreeAdapterTypes.Node)=>{if(n.nodeName==='main')main=n;else children(n).forEach(locate);};locate(tree);
  const firstHeading=(n:DefaultTreeAdapterTypes.Node):string=>/^h[1-3]$/u.test(n.nodeName)?displayText(content(n)):
    children(n).map(firstHeading).find(Boolean)??'';
  const walk=(n:DefaultTreeAdapterTypes.Node,scopeHeading='')=>{
    if(['nav','header','footer','script','style','template','noscript'].includes(n.nodeName))return;
    if(['section','article'].includes(n.nodeName))scopeHeading=firstHeading(n);
    if('tagName'in n&&n.tagName==='a'){
      const target=url(n.attrs.find(a=>a.name==='href')?.value,base),label=displayText(content(n));
      if(target&&label&&label.length<300)result.push({url:target,label,...(scopeHeading?{scopeHeading}:{})});
    }
    children(n).forEach(child=>walk(child,scopeHeading));
  };walk(main??tree);
  return result.filter((item,i)=>result.findIndex(other=>other.url===item.url&&other.label===item.label&&other.scopeHeading===item.scopeHeading)===i).slice(0,2000);
}

/** Page families come from retained alternates/pagination, never stripped arbitrary query parameters. */
export function buildWebSourceContext(pages:readonly TopoPage[],linksByPage:Record<string,CapturedLink[]>={}):WebSourceContext{
  const web=pages.filter(p=>obj(obj(p.artifact).source).kind==='web_snapshot');
  const parents=new Map<string,string>();
  const root=(s:string):string=>{const p=parents.get(s);if(!p){parents.set(s,s);return s;}if(p===s)return s;const r=root(p);parents.set(s,r);return r;};
  const join=(a:string,b:string)=>{if(a&&b){const x=root(a),y=root(b);if(x!==y)parents.set(y,x);}};
  const byUrl=new Map<string,TopoPage[]>();
  for(const p of web){const u=url(p.sourceUrl);if(u)byUrl.set(u,[...(byUrl.get(u)??[]),p]);}
  for(const p of web){
    const u=url(p.sourceUrl),snapshot=obj(obj(p.artifact).webSnapshot);root(u);
    for(const alt of arr(snapshot.hreflang)){const target=url(alt.url,u);if(byUrl.has(target))join(u,target);}
    for(const next of Array.isArray(snapshot.nextLinks)?snapshot.nextLinks:[]){const target=url(next,u);if(byUrl.has(target))join(u,target);}
  }
  const language=(p:TopoPage)=>{
    const snapshot=obj(obj(p.artifact).webSnapshot),u=url(p.sourceUrl);
    const exact=arr(snapshot.hreflang).find(a=>url(a.url,u)===u&&a.language!=='x-default');
    if(exact)return String(exact.language).split('-')[0]!;
    const family=arr(snapshot.hreflang).find(a=>a.language!=='x-default'&&url(a.url,u)&&u&&new URL(url(a.url,u)).pathname===new URL(u).pathname);
    return String(family?.language??obj(p.artifact).locale??'und').split('-')[0]!;
  };
  const rank=(p:TopoPage)=>language(p)==='pt'?0:language(p)==='en'?1:2;
  const families=new Map<string,TopoPage[]>();for(const p of web){const r=root(url(p.sourceUrl));families.set(r,[...(families.get(r)??[]),p]);}
  const familyFor=new Map<string,string>(),familyPages=new Map<string,TopoPage[]>();
  const continuationOrder=new Map<string,number>();
  for(const members of families.values()){
    members.sort((a,b)=>rank(a)-rank(b)||url(a.sourceUrl).length-url(b.sourceUrl).length||url(a.sourceUrl).localeCompare(url(b.sourceUrl))||a.pageNumber-b.pageNumber);
    const key=evidenceHash({recipe:WEB_REVIEW_RECIPE,origin:url(members[0]!.sourceUrl)});
    familyPages.set(key,members);for(const p of members)familyFor.set(p.id,key);
    for(const lang of new Set(members.map(language))){
      const remaining=members.filter(p=>language(p)===lang),queue=[remaining[0]!],seen=new Set<string>();let index=0;
      while(queue.length||remaining.some(p=>!seen.has(p.id))){
        const p=queue.shift()??remaining.find(p=>!seen.has(p.id))!;if(seen.has(p.id))continue;
        seen.add(p.id);continuationOrder.set(p.id,index++);
        const next=obj(obj(p.artifact).webSnapshot).nextLinks;
        for(const target of Array.isArray(next)?next:[])queue.push(...remaining.filter(other=>url(other.sourceUrl)===url(target,p.sourceUrl??undefined)&&!seen.has(other.id)));
      }
    }
  }
  const familyAt=(u:string)=>{const p=byUrl.get(url(u))?.[0];return p?familyFor.get(p.id):undefined;};
  const title=(p:TopoPage)=>displayText(p.sourceTitle).replace(/\s*\|.*$/u,'').replace(/\s+\d+\/\d+$/u,'')||
    displayText(arr(obj(p.artifact).sections).find(s=>s.headingLevel===1)?.heading)||
    displayText(arr(obj(p.artifact).sections)[0]?.heading)||String(p.sourceUrl);
  const generic=/^(?:sectors?|sectores?|setores?|areas?|home|intro|introduction|introducao|logistics|logistica|history|historia|geology|geologia|boulder|bloco|sport|desportiva|restrictions|restricoes|ethics.*|etica.*|anchors|ancoragens)$/u;
  const isIndex=(value:string)=>/^(?:sectors?|sectores?|setores?|areas?|home|intro|introduction|introducao|boulder|bloco|sport|desportiva)$/u.test(norm(value));
  const hasRoutes=(p:TopoPage)=>arr(obj(p.artifact).tables).some(t=>{
    const headers=(Array.isArray(t.headers)?t.headers:[]).map((h:unknown)=>norm(obj(h).text??h));
    return headers.some((h:string)=>['route name','nome da via','name','nome','via'].includes(h))&&headers.some((h:string)=>['grade','grau','difficulty','dificuldade','cotacao'].includes(h));
  });
  const groupParent=new Map<string,string>(),issues:WebSourceContext['issues']=[];
  for(const [key,members] of familyPages){
    const first=members[0]!;
    if(members.some(hasRoutes)||generic.test(norm(title(first))))continue;
    if(!members.some(p=>arr(obj(p.artifact).sections).some(s=>/^(?:sectors?|sectores?|setores?)$/u.test(norm(s.heading)))))continue;
    for(const p of members)for(const link of linksByPage[p.id]??[]){
      const child=familyAt(link.url);if(!child||child===key||!familyPages.get(child)?.some(hasRoutes))continue;
      const prior=groupParent.get(child);
      if(prior&&prior!==key){issues.push({code:'ambiguous_place_parent',pageId:p.id,message:`More than one overview links to ${link.label}`});continue;}
      groupParent.set(child,key);
    }
  }
  const order=new Map<string,number>();let ordinal=0;
  for(const p of [...web].sort((a,b)=>rank(a)-rank(b)||a.pageNumber-b.pageNumber)){
    if(hasRoutes(p)||!generic.test(norm(title(p))))continue;
    for(const link of linksByPage[p.id]??[]){const f=familyAt(link.url);if(f){const g=groupParent.get(f)??f;if(!order.has(g))order.set(g,ordinal++);}}
  }
  const contexts:WebPageContext[]=web.map(p=>{
    const familyKey=familyFor.get(p.id)!,groupKey=groupParent.get(familyKey)??familyKey,members=familyPages.get(familyKey)!;
    const first=members.find(m=>language(m)===language(p))??members[0]!;
    const isPlace=members.some(hasRoutes)||[...groupParent.values()].includes(familyKey);
    return {pageId:p.id,familyKey,groupKey,title:title(p),language:language(p),
      role:isIndex(title(p))?'index':hasRoutes(p)?p.id===first.id?'details':'continuation':isPlace?'overview':'context',order:0,
      areaName:isPlace?title(p):'',links:linksByPage[p.id]??[]};
  });
  const groupKeys=[...new Set(contexts.map(p=>p.groupKey))];
  const groupTitle=(key:string)=>title(familyPages.get(key)![0]!);
  groupKeys.sort((a,b)=>{
    const place=(key:string)=>contexts.some(p=>p.groupKey===key&&p.role!=='context');
    const index=(key:string)=>isIndex(groupTitle(key));
    return Number(index(b))-Number(index(a))||Number(place(b))-Number(place(a))||(order.get(a)??1e6)-(order.get(b)??1e6)||groupTitle(a).localeCompare(groupTitle(b),'pt')||a.localeCompare(b);
  });
  let pageOrder=0;
  const groups=groupKeys.map((key,index)=>{
    const members=contexts.filter(p=>p.groupKey===key);
    const pageNumber=(id:string)=>web.find(p=>p.id===id)!.pageNumber;
    members.sort((a,b)=>(a.language==='pt'?0:a.language==='en'?1:2)-(b.language==='pt'?0:b.language==='en'?1:2)||
      Number(b.role==='overview')-Number(a.role==='overview')||
      (order.get(a.familyKey)??pageNumber(familyPages.get(a.familyKey)![0]!.id))-(order.get(b.familyKey)??pageNumber(familyPages.get(b.familyKey)![0]!.id))||
      continuationOrder.get(a.pageId)!-continuationOrder.get(b.pageId)!||pageNumber(a.pageId)-pageNumber(b.pageId));
    members.forEach(p=>{p.order=pageOrder++;});
    return {key,title:groupTitle(key),pageIds:members.map(p=>p.pageId),order:index};
  });
  const value={schemaVersion:1 as const,recipe:WEB_REVIEW_RECIPE,pages:contexts.sort((a,b)=>a.order-b.order),groups,issues};
  return {...value,sha256:evidenceHash(value)};
}
