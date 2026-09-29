// Fixed, root-launched operational configuration repair. Runs inside the pinned
// API container as its normal UID; no credentials leave that container.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {SOURCE_ID,SNAPSHOT_ID,DOCUMENT_ID,MANIFEST_SHA,ARCHIVE_SHA,successfulCaptureSettings,RESCHEDULE_SQL} from './cabo-capture-settings.mjs';

const mode=process.argv[2];
assert.ok(['check','apply'].includes(mode));
const {readPrivateRuntimeFile,readRuntimeToken}=await import('/app/apps/api/dist/runtimeSecret.js');
const databaseBytes=await readPrivateRuntimeFile('/run/secrets/api-database-url',4096);
try {process.env.DATABASE_URL=databaseBytes.toString('utf8').trim();}finally{databaseBytes.fill(0);}
const {pool}=await import('/app/apps/api/dist/db.js');
try {
  const bytes=await readFile(`/var/lib/rockingest/evidence/web-capture/manifests/sha256/3e/${MANIFEST_SHA}.json`);
  assert.equal(createHash('sha256').update(bytes).digest('hex'),MANIFEST_SHA);
  const binding=await pool.query(`SELECT s.id::text,s.source_document_id::text AS "documentId",s.web_source_id::text AS "sourceId",
    s.manifest_sha256 AS "manifestSha256",s.archive_sha256 AS "archiveSha256",s.status,s.page_count AS "pageCount",d.sha256 AS "documentSha256"
    FROM web_snapshots s JOIN source_documents d ON d.id=s.source_document_id WHERE s.id=$1`,[SNAPSHOT_ID]);
  assert.deepEqual(binding.rows,[{id:SNAPSHOT_ID,documentId:DOCUMENT_ID,sourceId:SOURCE_ID,manifestSha256:MANIFEST_SHA,
    archiveSha256:ARCHIVE_SHA,status:'completed',pageCount:121,documentSha256:ARCHIVE_SHA}]);
  const active=(await pool.query("SELECT count(*)::int AS total FROM web_source_checks WHERE web_source_id=$1 AND status IN('queued','processing')",[SOURCE_ID])).rows[0].total;
  assert.equal(active,0,'do not change a source with an active capture');
  const base=`http://127.0.0.1:4100/api/web-sources/${SOURCE_ID}`;
  const get=await fetch(base,{signal:AbortSignal.timeout(10000)});assert.equal(get.status,200);
  const current=(await get.json()).webSource;
  const settings=successfulCaptureSettings(JSON.parse(bytes),current);
  const before={checkIntervalMinutes:current.checkIntervalMinutes,nextCheckAt:current.nextCheckAt,crawlConfig:current.crawlConfig};
  let after=current;
  if(mode==='apply') {
    const token=await readRuntimeToken('/run/secrets/internal-mutation-token');
    const response=await fetch(base,{method:'PATCH',headers:{'content-type':'application/json',authorization:`Bearer ${token}`},
      body:JSON.stringify(settings),signal:AbortSignal.timeout(10000)});
    assert.equal(response.status,200,'native internal settings API must authorize this fixed machine action');
    const patched=(await response.json()).webSource;
    assert.equal(patched.id,SOURCE_ID);assert.equal(patched.checkIntervalMinutes,43200);
    assert.deepEqual(patched.crawlConfig,settings.crawlConfig);
    // The installed older API does not recalculate next_check_at on interval
    // edits. Repair only that scheduler field, guarded against concurrent edits.
    const version=(await pool.query("SELECT updated_at::text AS version FROM web_sources WHERE id=$1 AND check_interval_minutes=43200 AND crawl_config_json=$2::jsonb",
      [SOURCE_ID,settings.crawlConfig])).rows[0]?.version;
    assert.ok(version);assert.equal(new Date(version).toISOString(),patched.updatedAt);
    const rescheduled=await pool.query(RESCHEDULE_SQL,[SOURCE_ID,settings.crawlConfig,version]);
    assert.equal(rescheduled.rowCount,1,'settings changed concurrently; do not overwrite another operation');
    const verify=await fetch(base,{signal:AbortSignal.timeout(10000)});assert.equal(verify.status,200);
    after=(await verify.json()).webSource;
    assert.equal(after.monitoringStatus,'active');assert.equal(after.checkIntervalMinutes,43200);
    assert.deepEqual(after.crawlConfig,settings.crawlConfig);
    assert.ok(Date.parse(after.nextCheckAt)>=Date.parse(after.lastCheckedAt)+30*86400000-1);
    assert.equal((await pool.query("SELECT count(*)::int AS total FROM web_source_checks WHERE web_source_id=$1 AND status IN('queued','processing')",[SOURCE_ID])).rows[0].total,0);
  }
  console.log(JSON.stringify({schemaVersion:'rockingest.cabo-capture-settings-adoption.v1',observedAt:new Date().toISOString(),mode,
    sourceId:SOURCE_ID,snapshotId:SNAPSHOT_ID,manifestSha256:MANIFEST_SHA,archiveSha256:ARCHIVE_SHA,
    before,settings,after:mode==='apply'?{checkIntervalMinutes:after.checkIntervalMinutes,nextCheckAt:after.nextCheckAt,crawlConfig:after.crawlConfig}:null,
    omittedOriginalFields:{maxAssetsPerPage:'not recorded; use the existing 200-asset worker ceiling',
      allowedAssetHosts:'derived only from captured and final asset URLs in the verified successful manifest'},
    captureQueued:false,humanAction:false,canonicalCatalogWrites:0,sourceAndApprovalWrites:0}));
}finally{await pool.end();}
