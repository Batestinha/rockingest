import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFile,readdir,writeFile,mkdir,stat} from 'node:fs/promises';
import test from 'node:test';
import pg from 'pg';
import Fastify from 'fastify';

const databaseUrl=process.env.SNAPSHOT_MAINTENANCE_TEST_DATABASE_URL;
const databaseTest=databaseUrl?test:test.skip;
databaseTest('partial cleanup preserves retained evidence, rejects approvals and records only a machine action',async()=>{
  const admin=new pg.Pool({connectionString:databaseUrl});
  const name=`snapshot_cleanup_${randomUUID().replaceAll('-','')}`;
  await admin.query(`DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='climbing_api')
    THEN CREATE ROLE climbing_api NOLOGIN; END IF; END $$`);
  await admin.query(`CREATE DATABASE ${name}`);
  const url=new URL(databaseUrl!);url.pathname=`/${name}`;
  const db=new pg.Pool({connectionString:url.toString()});
  let nativePool:pg.Pool|undefined;
  const app=Fastify();
  const target='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb',keep='862f3dfa-b0c0-4d60-9716-3f63a608f3ad';
  const source='dc6996da-9767-4c42-a62e-4ff7fb78e6e3';
  const partial='58701b9a-1163-4526-bc9c-9c2ba31a2367',retained='0587ff71-3153-45eb-b1f2-ca70e419a07e';
  const targetSha='17ff13db3642f7ff057436a0e04474674e734e019a8e0bcc171888ad0e2c755b';
  const keepSha='c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3';
  const root=`/tmp/${name}`;
  try{
    const migrations=new URL('../../../db/migrations/',import.meta.url);
    const files=(await readdir(migrations)).filter(f=>/^\d{3}_.*\.sql$/.test(f)).sort();
    // This maintenance boundary concerns retained pre-workflow snapshots. Seed
    // their real historical schema, then prove the additive migration preserves
    // their evidence and cleanup restrictions without inventing completed tasks.
    for(const file of files.filter(file=>file<'076_'))
      await db.query(await readFile(new URL(file,migrations),'utf8'));
    await mkdir(root);
    for(const file of ['partial.zip','retained.zip','partial.json','retained.json','shared.png','partial.png'])
      await writeFile(`${root}/${file}`,`fixture:${file}`);
    for(const [id,sha,file] of [[target,targetSha,'partial.zip'],[keep,keepSha,'retained.zip']])
      await db.query(`INSERT INTO source_documents(id,original_filename,media_type,sha256,storage_path,source_kind)
        VALUES($1,$2,'application/zip',$3,$4,'web_snapshot')`,[id,file,sha,`${root}/${file}`]);
    await db.query(`INSERT INTO web_sources(id,display_name,start_url,normalized_url)
      VALUES($1,'Fixture Cabo','https://example.test','https://example.test')`,[source]);
    for(const [snapshot,document,sha,status,pages,filename,age] of [
      [retained,keep,keepSha,'completed',121,'retained',2],
      [partial,target,targetSha,'partial',100,'partial',1]]){
      const check=(await db.query(`INSERT INTO web_source_checks(web_source_id,trigger_kind,status)
        VALUES($1,'manual','completed') RETURNING id`,[source])).rows[0].id;
      await db.query(`INSERT INTO web_snapshots(id,web_source_id,web_source_check_id,source_document_id,status,
        manifest_sha256,manifest_storage_path,archive_sha256,archive_storage_path,page_count,captured_at)
        VALUES($1,$2,$3,$4,$5,$6,$7,$6,$8,$9,now()-make_interval(days=>$10))`,
        [snapshot,source,check,document,status,sha,`${root}/${filename}.json`,`${root}/${filename}.zip`,pages,age]);
    }
    const run=(await db.query(`INSERT INTO ingestion_runs(source_document_id,status)
      VALUES($1,'completed') RETURNING id`,[target])).rows[0].id;
    await db.query(`INSERT INTO source_pages(source_document_id,ingestion_run_id,page_number,image_storage_path,text_content)
      VALUES($1,$2,1,$3,'fixture extraction')`,[target,run,`${root}/partial.png`]);
    for(const [doc,file] of [[target,'shared.png'],[keep,'shared.png'],[target,'partial.png']])
      await db.query(`INSERT INTO source_assets(source_document_id,asset_type,media_type,storage_path)
        VALUES($1,'image','image/png',$2)`,[doc,`${root}/${file}`]);
    // The same captured page exists in both snapshots. Its null live document
    // link after cleanup must not protect this file forever as an unknown source.
    const version=(await db.query(`INSERT INTO web_page_versions(web_source_id,requested_url,normalized_url,final_url,
      http_status,content_sha256,semantic_sha256,change_fingerprint_sha256,content_storage_path,captured_at)
      VALUES($1,'https://example.test/page','https://example.test/page','https://example.test/page',200,$2,$2,$2,$3,now())
      RETURNING id`,[source,keepSha,`${root}/shared.png`])).rows[0].id;
    for(const snapshot of [partial,retained])await db.query(`INSERT INTO web_snapshot_pages(web_snapshot_id,
      web_page_version_id,page_number,page_key,source_url) VALUES($1,$2,1,'fixture-page','https://example.test/page')`,[snapshot,version]);
    await db.query('INSERT INTO workspace_documents(id) VALUES($1)',[source]);
    await db.query(`INSERT INTO source_versions(workspace_document_id,source_document_id,created_at)
      VALUES($1,$2,now()-interval '2 days'),($1,$3,now()-interval '1 day')`,[source,keep,target]);
    for(const file of files.filter(file=>file>='076_'))
      await db.query(await readFile(new URL(file,migrations),'utf8'));
    const before=(await db.query('SELECT to_jsonb(s) AS value FROM web_snapshots s WHERE id=$1',[retained])).rows[0].value;
    const operationSql=await readFile(new URL('../../../ops/topo-qualification/discard-partial-cabo.sql',import.meta.url),'utf8');
    // No receipt, no unlink; captured evidence remains immutable.
    await assert.rejects(db.query('UPDATE web_snapshots SET source_document_id=NULL WHERE id=$1',[partial]),/immutable/);
    await assert.rejects(db.query(`INSERT INTO source_purge_intents(source_document_id,reason) VALUES($1,'snapshot_discarded')`,[target]),/constraint/);
    await assert.rejects(db.query(`INSERT INTO source_purge_intents(source_document_id,reason) VALUES($1,'maintenance_discarded')`,[target]),/immutable machine cleanup record/);
    const insertOperation=`INSERT INTO source_snapshot_maintenance_discards(web_source_id,snapshot_id,source_document_id,
      source_sha256,retained_snapshot_id,retained_document_id,retained_sha256,operation_ref,reason)
      VALUES($1,$2,$3,$4,$5,$6,$7,'fixture-operation','user_requested_partial_cleanup')`;
    await assert.rejects(db.query(insertOperation,[source,retained,keep,keepSha,partial,target,targetSha]),/unreviewed partial/);
    await assert.rejects(db.query(insertOperation,[source,partial,target,'0'.repeat(64),retained,keep,keepSha]),/unreviewed partial/);
    await db.query('BEGIN');
    await db.query(`INSERT INTO document_final_stamps(source_document_id,ingestion_run_id,review_set_sha256,
      approved_set_sha256,review_set,outcome,reviewer_user_id,request_id)
      VALUES($1,$2,$3,$3,'{}','reviewed_empty',$4,$5)`,[target,run,targetSha,randomUUID(),randomUUID()]);
    await assert.rejects(db.query(insertOperation,[source,partial,target,targetSha,retained,keep,keepSha]),/unreviewed partial/);
    await db.query('ROLLBACK');
    // Human decision fixtures are rolled back, never edited or deleted.
    await db.query('BEGIN');
    await db.query(`INSERT INTO source_page_decisions(cycle_id,source_page_id,evidence_sha256,proposed_output_sha256,
      decision,actor_user_id,request_id) SELECT $1,p.id,$2,$2,'approved',$3,$4 FROM source_pages p
      WHERE p.source_document_id=$5`,[run,targetSha,randomUUID(),randomUUID(),target]);
    await assert.rejects(db.query(insertOperation,[source,partial,target,targetSha,retained,keep,keepSha]),/unreviewed partial/);
    await db.query('ROLLBACK');
    assert.equal((await db.query(`SELECT has_table_privilege('climbing_api','source_snapshot_maintenance_discards','INSERT') AS allowed`)).rows[0].allowed,false);
    await db.query(operationSql);
    await assert.rejects(db.query('UPDATE source_snapshot_maintenance_discards SET operation_ref=$1',['changed']),/immutable|retained/);
    await assert.rejects(db.query('UPDATE web_snapshots SET source_document_id=NULL WHERE id=$1',[partial]),/immutable/);
    await db.query('GRANT SELECT ON ALL TABLES IN SCHEMA public TO climbing_api');
    await db.query('GRANT INSERT ON source_purge_receipts TO climbing_api');
    await db.query('GRANT INSERT,UPDATE ON document_review_epochs TO climbing_api');
    await db.query('GRANT UPDATE ON source_documents,source_pages,source_captures,extraction_artifacts,rendered_page_tables,parser_gap_clusters TO climbing_api');
    const apiUrl=new URL(url);apiUrl.searchParams.set('options','-crole=climbing_api');
    process.env.DATABASE_URL=apiUrl.toString();process.env.STORAGE_DIR=root;
    const {pool}=await import('./db.js');nativePool=pool;
    const {advanceSourcePurgeOnce}=await import('./sourcePurge.js');
    await advanceSourcePurgeOnce(false);
    const receipt=(await db.query('SELECT * FROM source_purge_receipts WHERE source_document_id=$1',[target])).rows[0];
    assert.equal(receipt.reason,'maintenance_discarded');assert.equal(receipt.actor_user_id,null);
    assert.ok(receipt.deletion.files.some((f:{path:string;state:string})=>f.path===`${root}/shared.png`&&f.state==='shared'));
    for(const file of ['partial.zip','partial.json','partial.png'])await assert.rejects(stat(`${root}/${file}`),{code:'ENOENT'});
    for(const file of ['retained.zip','retained.json','shared.png'])assert.equal(await readFile(`${root}/${file}`,'utf8'),`fixture:${file}`);
    assert.equal((await db.query('SELECT image_storage_path,text_content FROM source_pages WHERE source_document_id=$1',[target])).rows[0].text_content,null);
    await db.query('UPDATE web_snapshots SET source_document_id=NULL WHERE id=$1',[partial]);
    const {registerWebSourceRoutes}=await import('./routes/webSources.js');
    await registerWebSourceRoutes(app);
    const get=await app.inject({method:'GET',url:`/api/web-sources/${source}`});
    assert.equal(get.statusCode,200);assert.equal(get.json().webSource.latestSnapshotId,retained);
    assert.equal(get.json().webSource.latestSourceDocumentId,keep);
    const list=await app.inject({method:'GET',url:'/api/web-sources'});
    assert.equal(list.json().webSources[0].snapshotCount,1);
    assert.equal(list.json().webSources[0].latestSnapshotId,retained);
    const history=await app.inject({method:'GET',url:`/api/web-sources/${source}/snapshots`});
    assert.equal(history.json().pagination.total,1);assert.equal(history.json().snapshots[0].id,retained);
    const {documentSource}=await import('./documentReview.js');
    assert.equal((await documentSource(pool,source)).id,keep,'legacy review resolves the retained source, including source versions');
    const {sourceDetail}=await import('./routes/sourceQueue.js');
    const detail=await sourceDetail(pool,source);
    assert.equal(detail.source.documentId,keep);assert.equal(detail.snapshotTotal,2,'audit history remains immutable');
    const discardedSnapshot=detail.snapshots.find(s=>s.id===partial);
    assert.ok(discardedSnapshot);
    assert.equal(discardedSnapshot.purgeReason,'maintenance_discarded');
    assert.equal((await db.query(`SELECT source_document_id FROM web_snapshots WHERE web_source_id=$1
      AND source_document_id IS NOT NULL ORDER BY captured_at DESC,id DESC LIMIT 1`,[source])).rows[0].source_document_id,keep);
    assert.deepEqual((await db.query('SELECT to_jsonb(s) AS value FROM web_snapshots s WHERE id=$1',[retained])).rows[0].value,before);
    await assert.rejects(db.query('UPDATE web_snapshots SET source_document_id=$1 WHERE id=$2',[target,partial]),/immutable/);
    await assert.rejects(db.query('UPDATE web_snapshots SET source_document_id=NULL WHERE id=$1',[retained]),/immutable/);
    assert.equal(Number((await db.query('SELECT count(*) AS n FROM topo_export_approvals')).rows[0].n),0);
    assert.equal(Number((await db.query('SELECT count(*) AS n FROM document_final_stamps')).rows[0].n),0);
    // Separate future admin removal in the disposable fixture proves that the
    // already-deleted capture's audit links do not leak a shared file forever.
    await db.query(`INSERT INTO source_purge_intents(source_document_id,reason,actor_user_id)
      VALUES($1,'admin_removed',$2)`,[keep,randomUUID()]);
    await advanceSourcePurgeOnce(false);
    await assert.rejects(stat(`${root}/shared.png`),{code:'ENOENT'});
  } catch(error){
    console.error('Isolated cleanup fixture failure:',error);
    throw error;
  } finally{
    await app.close();await nativePool?.end();await db.end();
    // Pool.end() can resolve before PostgreSQL observes the socket close.
    // A normal drop waits for those exits and still rejects leaked connections.
    try{await admin.query(`DROP DATABASE ${name}`);}finally{await admin.end();}
  }
});
