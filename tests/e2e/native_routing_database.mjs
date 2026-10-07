// Disposable database only. Run after applying migrations through 062.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {randomUUID} from 'node:crypto';
import pg from 'pg';
import {TASK_TYPES} from '../../packages/core/dist/index.js';
import {migrateRoutingSnapshot} from '../../apps/api/dist/nativeRoutingMigration.js';
import {runMigrationLedger} from '../../apps/api/dist/migrationLedger.js';
const url=process.env.DATABASE_URL;
assert.equal(new URL(url).hostname.toLowerCase(),'rockingest-native-db-vnhoul');
const client=new pg.Client({connectionString:url}),lock=new pg.Client({connectionString:url});
await client.connect();await lock.connect();
try{
  const migration=await readFile('db/migrations/063_native_task_configurations.sql','utf8');
  const id='d6974104-d413-4cae-8ff5-80930f3a5a77';
  // Fresh installations do not acquire a default model, even with the historical placeholder account.
  await client.query('BEGIN');await client.query(migration);
  let current=(await client.query('SELECT routing FROM processing_settings')).rows[0].routing;
  assert.ok(Object.values(current.tasks).every(task=>task.primary===null));await client.query('ROLLBACK');
  await client.query("UPDATE agent_connections SET capabilities=$1 WHERE id=$2",[JSON.stringify({testedModels:['gpt-6-luna']}),id]);
  const legacy=randomUUID();
  await client.query(`INSERT INTO agent_calls(id,task,connection_id,model,settings_revision,state,input_sha256,lease_expires_at,reasoning_effort)
    VALUES($1,'topo_extraction',$2,'gpt-6-luna',4,'succeeded',$3,now(),'model_default')`,[legacy,id,'a'.repeat(64)]);
  const before=(await client.query('SELECT * FROM agent_calls WHERE id=$1',[legacy])).rows[0];
  await client.query('BEGIN');await assert.rejects(client.query(migration),/requires a snapshot/);await client.query('ROLLBACK');
  await client.query("UPDATE processing_settings SET routing=jsonb_set(jsonb_set(jsonb_set(routing,'{tasks,extraction,override}','null'),'{tasks,verification,override}','null'),'{tasks,recovery,override}','null')");
  const saved=(await client.query('SELECT revision,routing FROM processing_settings')).rows[0];
  const accounts=(await client.query(`SELECT id,provider,access_type AS "accessType",endpoint,enabled,configuration_revision AS "configurationRevision" FROM agent_connections ORDER BY id`)).rows;
  const selected={provider:'openai',model:'gpt-6-luna',reasoningEffort:'model_default',connectionId:id,basis:'starting_recommendation'};
  const snapshot=migrateRoutingSnapshot({expectedRevision:saved.revision,routing:saved.routing,accounts,
    previews:Object.keys(TASK_TYPES).map(task=>({task,next:selected,candidates:[selected]}))});
  await client.query('BEGIN');await client.query("SELECT set_config('rockingest.native_routing_snapshot',$1,true)",[JSON.stringify({...snapshot,expectedRevision:0})]);
  await assert.rejects(client.query(migration),/changed after migration snapshot/);await client.query('ROLLBACK');
  await client.query("SELECT set_config('rockingest.native_routing_snapshot',$1,false)",[JSON.stringify(snapshot)]);
  await runMigrationLedger(lock,client,'db/migrations');
  current=(await client.query('SELECT routing FROM processing_settings')).rows[0].routing;
  assert.equal(current.version,3);assert.equal(Object.keys(current.tasks).length,7);
  assert.ok(Object.values(current.tasks).every(task=>task.primary.model==='gpt-6-luna'&&Object.keys(task.primary.reasoningSettings).length===0));
  const after=(await client.query('SELECT * FROM agent_calls WHERE id=$1',[legacy])).rows[0];
  assert.equal(after.reasoning_settings,null);delete after.reasoning_settings;assert.deepEqual(after,before);
  const call=randomUUID();
  await client.query(`INSERT INTO agent_calls(id,task,connection_id,model,settings_revision,state,input_sha256,lease_expires_at,reasoning_effort,selection_reason,reasoning_settings)
    VALUES($1,'topo_extraction',$2,'gpt-6-luna',5,'running',$3,now()+interval '5 minutes','ultra_2','fallback',$4)`,[call,id,'b'.repeat(64),{'reasoning.effort':'ultra_2'}]);
  await assert.rejects(client.query("UPDATE agent_calls SET reasoning_settings='{}' WHERE id=$1",[call]),/pinned/);
  await client.query("UPDATE agent_calls SET state='failed' WHERE id=$1",[call]);
  await assert.rejects(client.query("DELETE FROM agent_calls WHERE id=$1",[call]),/immutable/);
  for(const settings of [{'thinkingConfig.thinkingBudget':-1},{'thinkingConfig.thinkingBudget':0}])
    await client.query(`INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,registry_version,connection_revision) VALUES($1,'gemini-2.5-flash',$2,'2026-10-06.1',1)`,[id,settings]);
  await assert.rejects(client.query(`INSERT INTO agent_connection_tests(connection_id,model,reasoning_settings,registry_version,connection_revision) VALUES($1,'gemini-2.5-flash',$2,'2026-10-06.1',1)`,[id,{'thinkingConfig.thinkingBudget':0}]),/duplicate key/);
  console.log(JSON.stringify({freshUnconfigured:true,missingSnapshotRejected:true,staleSnapshotRejected:true,preservedSelections:7,historicalCallsUnchanged:true,nativeSettingsImmutable:true,nativeCheckDeduplication:true}));
}finally{await client.end();await lock.end();}
