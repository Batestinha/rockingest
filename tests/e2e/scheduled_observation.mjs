// Read-only observations through the same UI projection and native queue probe.
import pg from 'pg';
import http from 'node:http';
import {pendingHeavyWork} from '/app/ops/production/pending-heavy-work.mjs';
const overview=await new Promise((resolve,reject)=>http.get('http://api:4100/api/workspace/v1/sources-overview/v2?stageProgress=1&workflowProgress=1',{
  headers:{host:'rockingest.topomare.de',cookie:'__Host-topomare-session=rockingest-e2e-session'}},response=>{
    const parts=[];response.on('data',part=>parts.push(part));response.on('end',()=>{
      if(response.statusCode!==200)return reject(new Error('Source overview failed: '+response.statusCode));
      try{resolve(JSON.parse(Buffer.concat(parts)));}catch(error){reject(error);}
    });
  }).on('error',reject));
const db=new pg.Client({connectionString:process.env.DATABASE_URL});await db.connect();
try{
  const jobs=await pendingHeavyWork(db);
  const calls=(await db.query("SELECT state,error_code,count(*)::int count FROM agent_calls GROUP BY state,error_code")).rows;
  const captures=(await db.query("SELECT id,filename,state,source_document_id FROM source_captures ORDER BY created_at")).rows;
  const stages=(await db.query("SELECT source_document_id,status FROM ingestion_runs ORDER BY created_at")).rows;
  const preparationProgress=(await db.query(`SELECT resource_id,phase,
    COALESCE(max((evidence->>'completedPages')::int),0) AS completed_pages
    FROM processing_checkpoints WHERE resource_type='capture' AND state='completed'
    GROUP BY resource_id,phase ORDER BY resource_id,phase`)).rows;
  console.log(JSON.stringify({sources:overview.items,jobs,calls,captures,stages,preparationProgress}));
}finally{await db.end();}
