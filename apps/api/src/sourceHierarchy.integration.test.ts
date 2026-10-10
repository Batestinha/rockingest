import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import pg from 'pg';
import {sourceOverview} from './routes/facts.js';
import {transition} from './workflow.js';

const url=process.env.SOURCE_HIERARCHY_TEST_DATABASE_URL;
test('source hierarchy survives search, family pagination and capture promotion',{skip:!url},async()=>{
  assert.equal(new URL(url!).pathname,'/rockingest_soak_test');
  assert.equal(process.env.TOPO_QA_DISPOSABLE,'1');
  const client=new pg.Client({connectionString:url});await client.connect();
  await client.query('BEGIN');
  try{
    const parent=randomUUID(),other=randomUUID(),child=randomUUID(),document=randomUUID();
    await client.query(`INSERT INTO web_sources(id,display_name,start_url,normalized_url,created_at)
      VALUES($1,'Hierarchy website','https://hierarchy.example/','https://hierarchy.example/',now()),
            ($2,'Older unrelated website','https://older.example/','https://older.example/',now()-interval '1 day')`,[parent,other]);
    const check=(await client.query("INSERT INTO web_source_checks(web_source_id,trigger_kind) VALUES($1,'initial') RETURNING id",[parent])).rows[0].id;
    const snapshot=(await client.query(`INSERT INTO web_snapshots(web_source_id,web_source_check_id,status,manifest_sha256,manifest_storage_path,captured_at)
      VALUES($1,$2,'completed',$3,'/isolated/hierarchy.json',now()) RETURNING id`,[parent,check,'c'.repeat(64)])).rows[0].id;
    await client.query(`INSERT INTO source_captures(id,filename,media_type,input_sha256,size_bytes,received_path,origin)
      VALUES($1,'Unique child topo.pdf','application/pdf',$2,20,$3,$4::jsonb)`,[child,'a'.repeat(64),'/isolated/'+child,
        JSON.stringify({kind:'web_attachment',webSourceId:parent,webSnapshotId:snapshot,sourceUrl:'https://cdn.example/topo.pdf',pageUrl:'https://hierarchy.example/sector'})]);
    const preparation=(await client.query(`INSERT INTO capture_preparation_jobs(capture_id,attempt,state,recipe_version)
      VALUES($1,1,'queued','isolated-hierarchy-fixture') RETURNING workflow_task_id`,[child])).rows[0];
    const first=await sourceOverview(client,{q:'',limit:1,offset:0});
    assert.equal(first.total,2,'Pagination counts root sources');
    assert.deepEqual(first.items.map(item=>item.sourceId),[parent,child]);
    assert.equal(first.items[1]!.parentSourceId,parent);
    assert.equal(first.items[1]!.originPageUrl,'https://hierarchy.example/sector');
    const second=await sourceOverview(client,{q:'',limit:1,offset:1});
    assert.deepEqual(second.items.map(item=>item.sourceId),[other]);
    const search=await sourceOverview(client,{q:'Unique child',limit:1,offset:0});
    assert.equal(search.total,1);
    assert.deepEqual(search.items.map(item=>item.sourceId),[parent,child],'A child match includes its parent');
    await client.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path)
      VALUES($1,'Unique child topo.pdf','application/pdf',$2,$3)`,[document,'b'.repeat(64),'/isolated/'+document]);
    await client.query("UPDATE source_captures SET state='promoted',source_document_id=$2 WHERE id=$1",[child,document]);
    const token=randomUUID();
    await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-workflow-claim'),hashtext($1))",[token]);
    assert.ok(await transition(client,'claim',{executor:'rockingest-preparation',serviceClass:'foreground',taskId:preparation.workflow_task_id,token,leaseSeconds:60}));
    await transition(client,'finish',{taskId:preparation.workflow_task_id,token,sha256:'d'.repeat(64),
      evidence:{fixture:'isolated hierarchy promotion boundary'},successors:[]});
    const promoted=await sourceOverview(client,{q:'Unique child',limit:1,offset:0});
    assert.deepEqual(promoted.items.map(item=>item.sourceId),[parent,document]);
    assert.equal(promoted.items[1]!.parentSourceId,parent);
    assert.equal(promoted.items[1]!.sourceUrl,'https://cdn.example/topo.pdf');
    const progress=await sourceOverview(client,{q:'Unique child',limit:1,offset:0},true);
    assert.ok('schemaVersion' in progress);
    if('schemaVersion' in progress){
      assert.equal(progress.schemaVersion,2);
      assert.equal(progress.items[1]!.progress.capture.state,'complete');
      assert.equal(progress.items[1]!.progress.extraction.completed,0);
      assert.equal(progress.items[1]!.progress.extraction.total,null);
      assert.equal(progress.items[1]!.progress.automatedComplete,false);
      assert.equal(progress.items[1]!.progress.sourceImages,undefined,'Strict clients keep the original V2 response shape');
      const detailed=await sourceOverview(client,{q:'Unique child',limit:1,offset:0},true,true);
      assert.deepEqual(detailed.items[1]!.progress.sourceImages,
        {saved:0,currentPage:null,savedOnCurrentPage:0,lastSavedAt:null},'New clients can request image progress explicitly');
    }
  }finally{await client.query('ROLLBACK');await client.end();}
});
