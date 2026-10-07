import {createHash} from 'node:crypto';
import {parse,type DefaultTreeAdapterTypes} from 'parse5';
import type {TopoPage} from './topoRecords.js';

type Node=DefaultTreeAdapterTypes.Node;
type Json=Record<string,unknown>;
const object=(value:unknown):Json=>value&&typeof value==='object'&&!Array.isArray(value)?value as Json:{};
const display=(value:string)=>value.replace(/[\s\u200b]+/gu,' ').trim();
const ignored=new Set(['script','style','template','noscript']);
const blockTags=new Set(['p','li','dt','dd','blockquote','figcaption','caption','pre',
  'h1','h2','h3','h4','h5','h6','div']);

/** Return both the capture parser's separated text and the original inline text. */
function textParts(node:Node):string[] {
  if(node.nodeName==='#text')return [(node as DefaultTreeAdapterTypes.TextNode).value];
  if('tagName' in node&&ignored.has(node.tagName))return [];
  if('tagName' in node&&node.tagName==='br')return [' '];
  return 'childNodes' in node?node.childNodes.flatMap(textParts):[];
}

const cache=new WeakMap<TopoPage,Map<string,string>>();

/**
 * Only reconstruct complete retained sections whose individual blocks match
 * hash-verified original HTML. Never accept arbitrary whitespace removal.
 * This comparison aid does not replace stored units, fields or citations.
 */
export function renderedHtmlSections(page:TopoPage):Map<string,string> {
  const prior=cache.get(page);if(prior)return prior;
  const result=new Map<string,string>();cache.set(page,result);
  const source=object(page.artifact);
  const bytes=page.rawHtmlBytes;
  if(object(source.source).kind!=='web_snapshot'||!bytes||bytes.length>8*1024*1024||
    !/^[a-f0-9]{64}$/u.test(page.rawSha256??'')||
    createHash('sha256').update(bytes).digest('hex')!==page.rawSha256)return result;
  const candidates=new Map<string,Set<string>>();
  const visit=(node:Node)=>{
    if('tagName' in node&&ignored.has(node.tagName))return;
    if('tagName' in node&&blockTags.has(node.tagName)) {
      const parts=textParts(node);
      const captured=display(parts.map(display).filter(Boolean).join(' '));
      const rendered=display(parts.join(''));
      const key=JSON.stringify([node.tagName,captured]);
      const values=candidates.get(key)??new Set<string>();values.add(rendered);candidates.set(key,values);
    }
    if('childNodes' in node)for(const child of node.childNodes)visit(child);
  };
  visit(parse(bytes.toString('utf8')));
  const blocks=new Map((Array.isArray(source.textBlocks)?source.textBlocks:[])
    .map(object).filter(block=>typeof block.blockKey==='string')
    .map(block=>[block.blockKey as string,block]));
  for(const item of Array.isArray(source.sections)?source.sections:[]) {
    const section=object(item),keys=section.bodyBlockKeys;
    if(typeof section.sectionKey!=='string'||typeof section.bodyText!=='string'||
      !Array.isArray(keys)||!keys.length)continue;
    const retained:string[]=[],rendered:string[]=[];
    for(const key of keys) {
      const block=blocks.get(String(key));
      if(!block||typeof block.tag!=='string'||typeof block.text!=='string')break;
      const values=candidates.get(JSON.stringify([block.tag,display(block.text)]));
      if(!values||values.size!==1)break;
      retained.push(block.text);rendered.push([...values][0]!);
    }
    if(retained.length===keys.length&&display(retained.join('\n'))===display(section.bodyText))
      result.set(section.sectionKey,display(rendered.join('\n')));
  }
  return result;
}

export function matchesRenderedHtmlNote(page:TopoPage,sectionKey:unknown,
  observed:unknown,retained:unknown):boolean {
  if(typeof sectionKey!=='string'||typeof observed!=='string'||typeof retained!=='string')return false;
  const artifact=object(page.artifact);
  const section=(Array.isArray(artifact.sections)?artifact.sections:[]).map(object)
    .find(item=>item.sectionKey===sectionKey);
  if(typeof section?.bodyText!=='string'||display(section.bodyText)!==display(retained))return false;
  return renderedHtmlSections(page).get(sectionKey)===display(observed);
}
