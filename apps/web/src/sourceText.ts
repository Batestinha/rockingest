/** Match with the same whitespace equivalence as citation verification. */
export function sourceTextRanges(text:string,quotes:string[]):{start:number;end:number}[]{
  let normalized='';const offsets:number[]=[];
  for(const match of text.matchAll(/\S+/gu)){
    if(normalized){normalized+=' ';offsets.push(match.index-1);}
    normalized+=match[0];
    for(let i=0;i<match[0].length;i++)offsets.push(match.index+i);
  }
  const ranges:{start:number;end:number}[]=[];
  for(const original of quotes){
    const quote=original.replace(/\s+/gu,' ').trim();if(!quote)continue;
    for(let start=normalized.indexOf(quote);start>=0;start=normalized.indexOf(quote,start+quote.length))
      ranges.push({start:offsets[start]!,end:offsets[start+quote.length-1]!+1});
  }
  ranges.sort((a,b)=>a.start-b.start||b.end-a.end);
  return ranges.reduce<{start:number;end:number}[]>((result,range)=>{
    const last=result.at(-1);if(last&&range.start<=last.end)last.end=Math.max(last.end,range.end);else result.push({...range});return result;
  },[]);
}
