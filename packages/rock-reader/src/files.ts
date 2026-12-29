import type {Context} from '@rock/contract'

export const base='/ingest/v1/'
export const post=(value:unknown)=>({method:'POST',body:JSON.stringify(value)})
type Chunk={offset:number;size:number;data:string}
type Progress=(bytes:number)=>void

export async function upload(request:Context['request'],file:File,progress:Progress){
  const key='ingest-upload-'+JSON.stringify([file.name,file.size,file.lastModified])
  const id=sessionStorage.getItem(key)??crypto.randomUUID()
  sessionStorage.setItem(key,id)
  let offset=0
  while(offset<file.size){
    const bytes=new Uint8Array(await file.slice(offset,offset+393216).arrayBuffer())
    let text=''
    for(let i=0;i<bytes.length;i+=8192)text+=String.fromCharCode(...bytes.subarray(i,i+8192))
    const result: {offset:number;id?:string}=await request(base+'upload',post({id,name:file.name,size:file.size,offset,data:btoa(text)}))
    if(result.offset<=offset||result.offset>file.size||result.offset===file.size&&!result.id)throw Error('Upload incomplete')
    offset=result.offset
    progress(offset)
  }
  sessionStorage.removeItem(key)
}
export async function read(request:Context['request'],url:string,progress:Progress,signal:AbortSignal){
  const parts:Uint8Array<ArrayBuffer>[]=[]
  let offset=0
  for(;;){
    const next:Chunk=await request(base+url+'&offset='+offset,{signal})
    const part=Uint8Array.from(atob(next.data),x=>x.charCodeAt(0))
    if(!part.length||next.offset!==offset+part.length||next.offset>next.size)throw Error('Invalid source')
    parts.push(part)
    progress(offset=next.offset)
    if(offset===next.size)return new Blob(parts,{type:url.startsWith('image?')?'image/png':'application/octet-stream'})
  }
}
