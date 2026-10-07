import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import Fastify from 'fastify';
import { evidenceOperation } from './evidenceReviewStore.js';
import { evidenceHandler } from './routes/reconciliation.js';

for (const code of ['55P03','40P01','40001']) {
  test(`a PostgreSQL review conflict ${code} rolls back and returns retryable 409`,async()=>{
    const statements:string[]=[];
    let released=false,written=false;
    const client={async query(statement:string){
      statements.push(statement);
      if(statement.includes('pg_advisory_xact_lock'))throw Object.assign(new Error('Private database detail'),{code});
      return {rows:[],rowCount:0};
    },release(){released=true;}};
    const app=Fastify();
    app.post('/review',evidenceHandler(async()=>evidenceOperation({connect:async()=>client},
      {topomareUserId:randomUUID(),displayName:'Synthetic QA reviewer'},'test.review',
      {requestId:randomUUID()},async()=>{written=true;return {approved:true};})));
    try {
      const response=await app.inject({method:'POST',url:'/review'});
      assert.equal(response.statusCode,409);
      assert.equal(response.json().error,'concurrent_review_change');
      assert.ok(!response.body.includes('Private database detail'));
      assert.equal(written,false);
      assert.equal(statements.at(-1),'ROLLBACK');
      assert.equal(released,true);
    }finally{await app.close();}
  });
}
