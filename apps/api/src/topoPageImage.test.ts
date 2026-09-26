import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import type {FastifyReply} from 'fastify';
import {sendSourcePageImage} from './routes/documents.js';

test('a captured web screenshot is served only with its immutable digest',async()=>{
  const root=await mkdtemp(path.join(os.tmpdir(),'topo-page-image-'));
  try {
    const bytes=Buffer.concat([Buffer.from('89504e470d0a1a0a','hex'),Buffer.alloc(32,1)]);
    const imagePath=path.join(root,'captured.png');
    await writeFile(imagePath,bytes);
    const digest=createHash('sha256').update(bytes).digest('hex');
    const response=(expectedSha256:string)=>{
      const result:{status:number;body:unknown}={status:200,body:null};
      const reply={code(status:number){result.status=status;return this;},
        header(){return this;},type(){return this;},send(body:unknown){result.body=body;return this;}};
      const client={query:async()=>({rowCount:1,rows:[{imageStoragePath:imagePath,expectedSha256}]})};
      return {client,reply:reply as unknown as FastifyReply,result};
    };
    const valid=response(digest);
    await sendSourcePageImage(valid.client,root,'00000000-0000-4000-8000-000000000001',valid.reply);
    assert.equal(valid.result.status,200);
    assert.deepEqual(valid.result.body,bytes);
    const changed=response('a'.repeat(64));
    await sendSourcePageImage(changed.client,root,'00000000-0000-4000-8000-000000000001',changed.reply);
    assert.equal(changed.result.status,404);
  } finally {await rm(root,{recursive:true,force:true});}
});
