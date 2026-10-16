/** RFC 8785 for the new reviewed-fact protocol. Legacy catalog hashes are unchanged. */
export function canonicalFactsJson(value:unknown):string {
  if(value===null)return 'null';
  if(typeof value==='boolean')return value?'true':'false';
  if(typeof value==='number'){
    if(!Number.isFinite(value))throw new TypeError('Canonical facts require finite JSON numbers');
    return JSON.stringify(value);
  }
  if(typeof value==='string'){
    for(const char of value){const cp=char.codePointAt(0)!;
      if(cp>=0xd800&&cp<=0xdfff)throw new TypeError('Canonical facts require valid Unicode scalar strings');}
    return JSON.stringify(value);
  }
  if(Array.isArray(value))return '['+value.map(canonicalFactsJson).join(',')+']';
  if(typeof value==='object')return '{'+Object.keys(value).sort().map(key=>
    canonicalFactsJson(key)+':'+canonicalFactsJson((value as Record<string,unknown>)[key])).join(',')+'}';
  throw new TypeError('Canonical facts require JSON values');
}
