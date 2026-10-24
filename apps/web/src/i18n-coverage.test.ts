import {describe,it,expect} from 'vitest';
import {readdirSync,readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import portuguese from './pt-PT.json' with {type:'json'};

// Interface copy reaches t() as literals, including both sides of a ternary and
// label maps used as keys (t(labels[key])). 2026-10-24: 85 such strings, such as
// "Pages captured" and "Processing paused", showed in English in Portuguese mode.
const directory=fileURLToPath(new URL('.',import.meta.url));
const literal=/(['"])((?:\\.|(?!\1).)*?)\1/gu;

function keyExpressions(source:string){
  const expressions:string[]=[];
  for(const match of source.matchAll(/\bt\(/gu)){
    let depth=1,index=match.index!+2;
    while(index<source.length&&depth){depth+=source[index]==='('?1:source[index]===')'?-1:0;index++;}
    const argument=source.slice(match.index!+2,index-1);
    expressions.push(argument.split(/,(?![^()]*\))/u)[0]!);
  }
  return expressions;
}

function interfaceKeys(source:string){
  const maps=new Map([...source.matchAll(/const (\w+)=\{([^{}]*)\}(?: as const)?;/gu)].map(match=>
    [match[1]!,[...match[2]!.matchAll(/:\s*(['"])((?:\\.|(?!\1).)*?)\1/gu)].map(value=>value[2]!)]));
  const keys=new Set<string>();
  for(const expression of keyExpressions(source)){
    for(const match of expression.matchAll(literal))keys.add(match[2]!.replace(/\\'/gu,"'"));
    for(const name of expression.matchAll(/\b(\w+)\[/gu))for(const value of maps.get(name[1]!)??[])keys.add(value);
  }
  // Status codes compared inside a key expression are not interface copy.
  return [...keys].filter(key=>/[A-Za-z]/u.test(key)&&!/^[a-z_]+$/u.test(key));
}

describe('Portuguese interface copy',()=>{
  it('translates every literal interface string passed to t()',()=>{
    const missing=readdirSync(directory).filter(file=>/\.tsx?$/u.test(file)&&!file.includes('.test.'))
      .flatMap(file=>interfaceKeys(readFileSync(directory+file,'utf8')).filter(key=>!(key in portuguese)).map(key=>`${file}: ${key}`));
    expect(missing).toEqual([]);
  });
});
