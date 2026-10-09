// Execute only inside the deployed API container. Credentials stay in that
// reviewed consumer; output contains public progress and aggregate call counts.
import {readFile} from 'node:fs/promises';
const since=process.argv[2];
if(!since||!Number.isFinite(Date.parse(since)))throw new Error('A deployment timestamp is required');
if(process.env.TOPO_QA_DISPOSABLE)throw new Error('A disposable provider stack cannot certify live completion');
process.env.DATABASE_URL=(await readFile('/run/secrets/api-database-url','utf8')).trim();
const {pool}=await import('/app/apps/api/dist/db.js');
const {sourceOverview}=await import('/app/apps/api/dist/routes/facts.js');
const {pendingHeavyWork}=await import('/app/ops/production/pending-heavy-work.mjs');
const db=await pool.connect();
try{
  await db.query('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY');
  await db.query("SET LOCAL jit=off;SET LOCAL statement_timeout='30s'");
  const overview=await sourceOverview(db,{q:'',limit:100,offset:0},true,true,true);
  if(overview.total!==overview.items.filter(row=>!row.parentSourceId).length)
    throw new Error('Live observation must include every root and child');
  const rootInputs=[];
  for(const row of overview.items.filter(row=>!row.parentSourceId)){
    if(row.sourceKind==='web')rootInputs.push(row.sourceUrl?.replace(/\/$/,''));
    else{
      const capture=(await db.query(`SELECT input_sha256 FROM source_captures
        WHERE id=$1 OR source_document_id=$2 ORDER BY created_at,id LIMIT 1`,[row.sourceId,row.documentId])).rows[0];
      rootInputs.push(capture?.input_sha256??null);
    }
  }
  const calls=(await db.query(`SELECT
    count(*) FILTER(WHERE a.state='succeeded' AND c.provider<>'compatible')::int AS real,
    count(*) FILTER(WHERE c.provider='compatible')::int AS fixture
    FROM agent_calls a JOIN agent_connections c ON c.id=a.connection_id
    JOIN codex_jobs j ON j.id=a.job_id AND j.workload='runtime_review'
    WHERE a.created_at >= $1`,[since])).rows[0];
  const jobs=await pendingHeavyWork(db);
  await db.query('COMMIT');
  console.log(JSON.stringify({observedAt:new Date().toISOString(),sources:overview.items,jobs,rootInputs,
    successfulRealProviderCalls:calls.real,fixtureProviderCalls:calls.fixture}));
}finally{db.release();await pool.end();}
