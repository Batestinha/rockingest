// Read-only consumer inside the pinned API container. Credentials stay there.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {lstat,realpath} from 'node:fs/promises';
const documentId='95c0af1d-d2f4-4a89-8fb8-5f8d3d1edaeb';
const retainedDocumentId='862f3dfa-b0c0-4d60-9716-3f63a608f3ad';
const sourceId='dc6996da-9767-4c42-a62e-4ff7fb78e6e3';
const retainedSnapshotId='0587ff71-3153-45eb-b1f2-ca70e419a07e';
const retainedSha='c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3';
const retainedManifestSha='3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d';
const {readPrivateRuntimeFile}=await import('/app/apps/api/dist/runtimeSecret.js');
const credential=await readPrivateRuntimeFile('/run/secrets/api-database-url',4096);
try{process.env.DATABASE_URL=credential.toString('utf8').trim();}finally{credential.fill(0);}
const {pool}=await import('/app/apps/api/dist/db.js');
async function hashProtectedFile(filename,expected){
  assert.ok(filename.startsWith('/var/lib/rockingest/evidence/'));
  const info=await lstat(filename);assert.ok(info.isFile()&&!info.isSymbolicLink());
  assert.equal(await realpath(filename),filename);
  const hash=createHash('sha256');
  for await(const chunk of createReadStream(filename,{signal:AbortSignal.timeout(180000)}))hash.update(chunk);
  assert.equal(hash.digest('hex'),expected);
  return info.size;
}
try{
  const retained=(await pool.query(`SELECT s.*,d.sha256,d.storage_path,d.metadata FROM web_snapshots s
    JOIN source_documents d ON d.id=s.source_document_id WHERE s.id=$1`,[retainedSnapshotId])).rows[0];
  assert.ok(retained);assert.equal(retained.web_source_id,sourceId);
  assert.equal(retained.source_document_id,retainedDocumentId);assert.equal(retained.status,'completed');
  assert.equal(retained.page_count,121);assert.equal(retained.sha256,retainedSha);
  assert.equal(retained.archive_sha256,retainedSha);assert.equal(retained.manifest_sha256,retainedManifestSha);
  assert.ok(!retained.metadata.originalDeletedAt);
  const archiveBytes=await hashProtectedFile(retained.storage_path,retainedSha);
  await hashProtectedFile(retained.manifest_storage_path,retainedManifestSha);
  const partial=(await pool.query(`SELECT s.id,s.web_source_id,s.source_document_id,s.status,s.page_count,s.archive_sha256,
    d.sha256,d.metadata FROM web_snapshots s JOIN source_documents d ON d.id=$2 WHERE s.id=$1`,
    ['58701b9a-1163-4526-bc9c-9c2ba31a2367',documentId])).rows[0];
  assert.ok(partial);assert.equal(partial.web_source_id,sourceId);assert.equal(partial.status,'partial');
  assert.equal(partial.page_count,100);assert.equal(partial.sha256,'17ff13db3642f7ff057436a0e04474674e734e019a8e0bcc171888ad0e2c755b');
  assert.equal(partial.archive_sha256,partial.sha256);
  assert.ok(partial.source_document_id===documentId||partial.source_document_id===null&&partial.metadata.originalDeletedAt);
  console.log(JSON.stringify({schemaVersion:'rockingest.partial-cabo-maintenance-check.v1',checkedAt:new Date().toISOString(),
    sourceId,partialSnapshotId:partial.id,partialDocumentId:documentId,partialPages:partial.page_count,
    retainedSnapshotId,retainedDocumentId,retainedPages:121,retainedArchiveSha256:retainedSha,
    retainedArchiveBytes:archiveBytes,retainedManifestSha256:retainedManifestSha,retainedBytesVerified:true,
    credentialsReadByConsumerOnly:true,credentialsEmitted:false,humanActions:0}));
}catch(error){console.error(JSON.stringify({phase:'partial_cleanup_check_failed',type:error.name}));process.exitCode=1;}
finally{await pool.end();}
