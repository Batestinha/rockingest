import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import test from 'node:test';
import Fastify from 'fastify';
import {archivedWorkspacePath,nativeArchiveUrl,registerNativeArchive,requestArchive} from './nativeArchive.js';
import {RockdevIngestionAuthority} from './rockdevBrowser.js';

const id='10000000-0000-4000-8000-000000000001',version='10000000-0000-4000-8000-000000000002';
const prefix='/api/rockdev/ingestion/v1/archive';

test('archive route maps only the bounded archive reads and edition selection',()=>{
  assert.equal(archivedWorkspacePath(prefix+'/sources?offset=30&q=Guide%20name&operation=write'),
    '/api/workspace/v1/sources-overview?q=Guide+name&offset=30&limit=30');
  assert.equal(archivedWorkspacePath(prefix+'/sources/'+id+'?documentId='+version),'/api/workspace/v1/sources/'+id+'/facts?documentId='+version);
  assert.throws(()=>archivedWorkspacePath(prefix+'/sources/'+id+'?documentId=remote-url'));
  assert.equal(archivedWorkspacePath(prefix+'/documents/'+id+'/topo-export/'+version),'/api/workspace/v1/documents/'+id+'/topo-export/'+version);
  for(const path of ['/processing-settings','/documents/'+id+'/topo-records/rebuild','/source-pages/'+id+'/image?url=https://example.invalid','/%2f%2fevil'])
    assert.equal(archivedWorkspacePath(prefix+path),null);
});

test('the frozen archive accepts the RockDev host only for read-only workspace routes',()=>{
  const headers={host:'rockdev.topomare.de'};
  assert.equal(nativeArchiveUrl({headers,method:'GET',url:'/api/workspace/v1/sources/'+id+'/facts'}),true);
  assert.equal(nativeArchiveUrl({headers,method:'POST',url:'/api/workspace/v1/sources/'+id+'/facts'}),false);
  assert.equal(nativeArchiveUrl({headers,method:'GET',url:'/api/internal/sources/'+id+'/facts'}),false);
  assert.equal(nativeArchiveUrl({headers,method:'GET',url:'/api/workspace/v1/model-settings'}),false);
});

test('archive downloads use a fresh RockDev view grant and forward the same session through the private boundary',async()=>{
  let view=false,count=0;
  const native=new RockdevIngestionAuthority(async input=>{
    assert.equal(input.headers.get('host'),'rockdev.topomare.de');
    assert.equal(input.pathAndQuery,'/v1/integrations/rockdev/ingestion/access');
    return view?Response.json({schemaVersion:1,actorId:id,permissions:{view:true,operate:false,review:false,configure:false}}):new Response(null,{status:403});
  });
  const app=Fastify();
  registerNativeArchive(app,'http://archive.invalid',native,async(input,init)=>{
    count++;
    assert.equal(String(input),'http://archive.invalid/api/workspace/v1/documents/'+id+'/source');
    const headers=new Headers(init?.headers);
    assert.equal(headers.get('host'),'rockdev.topomare.de');assert.equal(headers.get('cookie'),'__Host-topomare-session=fixture');
    assert.equal(headers.get('authorization'),null);assert.equal(headers.get('x-engine-actor'),null);
    return new Response('%PDF-1.7',{headers:{'content-type':'application/pdf','content-disposition':'attachment; filename="guide.pdf"'}});
  });
  const url=prefix+'/documents/'+id+'/source',headers={host:'rockdev.topomare.de',cookie:'__Host-topomare-session=fixture','x-engine-actor':version};
  try{
    assert.equal((await app.inject({url,headers})).statusCode,403);
    view=true;
    assert.equal((await app.inject({url,headers:{...headers,authorization:'Bearer forged'}})).statusCode,400);
    assert.equal((await app.inject({method:'POST',url,headers})).statusCode,423);
    assert.equal((await app.inject({url:prefix+'/model-settings',headers})).statusCode,404);
    const response=await app.inject({url,headers});
    assert.equal(response.statusCode,200);assert.equal(response.body,'%PDF-1.7');
    assert.equal(response.headers['cache-control'],'private, no-store');
    assert.equal(response.headers['content-disposition'],'attachment; filename="guide.pdf"');
    assert.equal(count,1);
  }finally{await app.close();}
});


test('streaming archive transport preserves the actual HTTP Host',async()=>{
  const upstream=createServer((request,response)=>{
    response.setHeader('content-type','text/plain');
    response.end(request.headers.host);
  });
  await new Promise<void>(resolve=>upstream.listen(0,'127.0.0.1',resolve));
  try{
    const address=upstream.address();
    assert.ok(address&&typeof address==='object');
    const result=await requestArchive(new URL('http://127.0.0.1:'+address.port+'/frozen-guide'),
      {headers:{host:'rockdev.topomare.de'},signal:AbortSignal.timeout(2000)});
    assert.equal(await result.text(),'rockdev.topomare.de');
  }finally{await new Promise<void>(resolve=>upstream.close(()=>resolve()));}
});
