import test from 'node:test'
import assert from 'node:assert/strict'
import {read,upload} from '../src/files.ts'

test('original download validates the byte sequence',async()=>{
 const signal=new AbortController().signal
 const parts=['YWJj','ZGVm']
 const request=async path=>{
   const offset=Number(path.split('offset=')[1])
   return {offset:offset+3,size:6,data:parts[offset/3]}
 }
 const blob=await read(request,'original?id=x',()=>{},signal)
 assert.equal(await blob.text(),'abcdef')
 await assert.rejects(read(async()=>({offset:3,data:'YQ==',size:3}),'original?id=x',()=>{},signal))
})

test('interrupted uploads use the same ticket and recheck the byte offset',async()=>{
 const map=new Map()
 globalThis.sessionStorage={getItem:k=>map.get(k),setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)}
 const file=new File([new Uint8Array(393218)],'source.pdf')
 let id
 await assert.rejects(upload(async(_,init)=>{id=JSON.parse(init.body).id;throw Error('offline')},file,()=>{}))
 const progress=[]
 await upload(async(path,init)=>{
   assert.equal(path,'/ingest/v1/upload')
   const body=JSON.parse(init.body)
   assert.equal(body.id,id)
   return body.offset===0?{offset:393216}:{id:'document',offset:file.size}
 },file,n=>progress.push(n))
 assert.deepEqual(progress,[393216,file.size])
 assert.equal(map.size,0)
})
