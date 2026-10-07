/** Internal machine scheduling only. No IAM, review, correction or approval calls. */
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';

const sha='c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3';
export const sealedSources=Object.freeze({
  production:Object.freeze({documentId:'862f3dfa-b0c0-4d60-9716-3f63a608f3ad',
    runId:'ee74c735-c87c-41bc-ae29-36f095750f0f',sourceSha256:sha}),
  qa:Object.freeze({documentId:'64825894-477e-4ebf-b84f-9f7a596b8446',
    runId:'8c2aa967-71ab-4072-a15d-7f56a4aa7df9',sourceSha256:sha})
});
const hash=/^[a-f0-9]{64}$/u;
const uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/u;
const fail=code=>{throw Object.assign(new Error('Sealed source scheduling gate rejected'),{code});};

export async function runSealedSourceJob({pool,currentTopoSource,enqueueTopoRecords,
  enumerateTopoUnits,evidenceHash,lockDocument}, {environment='production',action='check'}={}) {
  if(!Object.hasOwn(sealedSources,environment)||!['check','enqueue'].includes(action))fail('invalid_operation');
  if(environment==='qa'&&action!=='check')fail('qa_read_only');
  const expected=sealedSources[environment],client=await pool.connect();
  let inTransaction=false;
  try {
    await client.query(action==='check'?'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY':'BEGIN ISOLATION LEVEL SERIALIZABLE');
    inTransaction=true;
    await client.query("SET LOCAL statement_timeout='60s'");
    await client.query("SET LOCAL lock_timeout='5s'");
    if(action==='enqueue')await lockDocument(client,expected.documentId);
    const row=(await client.query(`SELECT d.id,d.sha256,d.source_kind,d.status AS source_status,
      r.id AS run_id,r.status AS run_status,r.next_page_number,
      rockingest_cycle_allowed(r.id) AS cycle_allowed,
      (SELECT count(*)::int FROM source_pages p WHERE p.ingestion_run_id=r.id) AS page_count
      FROM source_documents d JOIN ingestion_runs r ON r.source_document_id=d.id
      WHERE d.id=$1 ORDER BY r.created_at DESC,r.id DESC LIMIT 1`,[expected.documentId])).rows[0];
    if(!row||row.id!==expected.documentId||row.sha256!==sha||row.source_kind!=='web_snapshot' ||
      row.run_id!==expected.runId)fail('source_identity_mismatch');
    if(!row.cycle_allowed)fail('source_cycle_inactive');
    if(row.source_status!=='processed'||row.run_status!=='completed'||row.page_count!==121||row.next_page_number!==122)
      fail('source_not_complete');
    const existing=(await client.query(`SELECT id,state,source_document_id,ingestion_run_id,source_sha256,
      source_evidence_sha256,run_sha256,inventory_sha256,total_pages,input_json
      FROM topo_record_jobs WHERE source_document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`,
    [expected.documentId])).rows[0];
    if(existing&&(existing.ingestion_run_id!==expected.runId||existing.source_sha256!==sha))fail('job_identity_mismatch');
    if(existing?.state==='failed')fail('existing_job_failed');

    let job=existing,created=false,sourceEvidenceSha256;
    if(action==='check'||existing) {
      const current=await currentTopoSource(client,expected.documentId);
      if(current.source.id!==expected.documentId||current.source.sha256!==sha||
        current.run?.id!==expected.runId||!current.captureComplete||!current.sourceReadable||
        current.expectedPageCount!==121||current.pages.length!==121)fail('native_source_preflight_failed');
      if(current.pages.some((p,i)=>p.pageNumber!==i+1||!hash.test(current.imageSha256ByPage[p.id]??'')||
        p.artifact?.source?.kind!=='web_snapshot'||p.artifact?.mode!=='http_ssr_dom'||p.artifact?.ocrRegionSet!==undefined))
        fail('native_page_binding_failed');
      const units=enumerateTopoUnits(current.pages);
      if(units.filter(u=>u.kind==='route_row').length!==862)fail('route_inventory_mismatch');
      sourceEvidenceSha256=current.sourceEvidenceSha256;
      if(existing&&(existing.source_evidence_sha256!==sourceEvidenceSha256||
        existing.run_sha256!==current.runEvidenceSha256||existing.inventory_sha256!==evidenceHash(units)))
        fail('existing_job_stale');
      if(existing) {
        const input=existing.input_json?.pages;
        if(!Array.isArray(input)||input.length!==current.pages.length)fail('existing_input_stale');
        for(let i=0;i<current.pages.length;i++) {
          const page=current.pages[i],bound=input[i];
          if(bound.id!==page.id||bound.pageNumber!==page.pageNumber||
            bound.sourceUrl!==(page.sourceUrl??null)||bound.sourceStoragePath!==current.source.storage_path||
            bound.sourceMediaType!==current.source.media_type||bound.imageStoragePath!==page.imageStoragePath||
            bound.rawStoragePath!==(page.rawStoragePath??null)||
            bound.rawArchiveStoragePath!==(page.artifact?.webSnapshot?.rawHtml?.storagePath??null)||
            bound.layoutText!==(typeof page.artifact?.nativeLayoutText==='string'?page.artifact.nativeLayoutText:page.text??'')||
            bound.imageSha256!==current.imageSha256ByPage[page.id]||
            bound.rawSha256!==(page.rawSha256??page.artifact?.webSnapshot?.rawHtml?.sha256??null)||
            evidenceHash(bound.units)!==evidenceHash(units.filter(unit=>unit.pageId===page.id)))
            fail('existing_input_stale');
          const regions=page.artifact?.imageRegions??[];
          if(!Array.isArray(bound.imageRegions)||bound.imageRegions.length!==regions.length||
            bound.imageRegions.some((region,index)=>region.regionKey!==String(index)||
              region.sha256!==regions[index].sha256||region.archiveStoragePath!==regions[index].archiveStoragePath||
              evidenceHash(region.boundingBox??null)!==evidenceHash(regions[index].boundingBox??null)||
              (region.mediaType??null)!==(regions[index].mediaType??null)||
              (region.sourceUrl??null)!==(regions[index].sourceUrl??null)))
            fail('existing_image_input_stale');
        }
      }
    } else {
      // This native function rehashes originals/page images, decodes every page,
      // inventories printed rows and checks linked immutable image references.
      const result=await enqueueTopoRecords(client,expected.documentId);
      job=(await client.query(`SELECT id,state,source_document_id,ingestion_run_id,source_sha256,
        source_evidence_sha256,run_sha256,inventory_sha256,total_pages,input_json
        FROM topo_record_jobs WHERE id=$1`,[result.id])).rows[0];
      created=true;
      sourceEvidenceSha256=job?.source_evidence_sha256;
    }
    if(job) {
      if(!uuid.test(job.id)||job.source_document_id!==expected.documentId||job.ingestion_run_id!==expected.runId||
        job.source_sha256!==sha||job.total_pages!==121||!hash.test(job.source_evidence_sha256)||
        !hash.test(job.run_sha256)||!hash.test(job.inventory_sha256)||
        !['queued','running','passes_complete','finalizing','succeeded'].includes(job.state))fail('native_job_binding_failed');
      const pages=job.input_json?.pages;
      if(!Array.isArray(pages)||pages.length!==121||pages.some((p,i)=>p.pageNumber!==i+1||
        p.sourceSha256!==sha||!uuid.test(p.id)||!hash.test(p.imageSha256)||!hash.test(p.rawSha256)||
        !Array.isArray(p.units)||!Array.isArray(p.imageRegions)))fail('native_job_input_failed');
      if(pages.flatMap(p=>p.units).filter(u=>u.kind==='route_row').length!==862||
        pages.reduce((count,p)=>count+p.imageRegions.length,0)!==2049)fail('native_job_inventory_failed');
    }
    await client.query('COMMIT');inTransaction=false;
    return {schemaVersion:'rockingest.sealed-source-machine-job.v1',checkedAt:new Date().toISOString(),
      environment,action,machinePrincipal:'machine:sealed-topo-qualification',...expected,
      sourceEvidenceSha256,completedSourcePages:121,routeRows:862,
      jobId:job?.id??null,jobState:job?.state??null,modelJobsQueued:created?1:0,
      existingJobReused:Boolean(existing),reviewWrites:0,approvalsCreated:0,
      catalogProposalWrites:0,productionAcceptance:false};
  } catch(error) {
    if(inTransaction)await client.query('ROLLBACK');
    throw error;
  } finally {client.release();}
}

if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href) {
  let pool;
  // This timer terminates this command process only, never the API server.
  const timer=setTimeout(()=>process.exit(124),55*60*1000);
  try {
    assert.equal(process.argv.length,2);
    const environment=process.env.TOPO_QUALIFICATION_ENVIRONMENT??'production';
    const action=process.env.TOPO_QUALIFICATION_ACTION??'check';
    if(!Object.hasOwn(sealedSources,environment)||!['check','enqueue'].includes(action))fail('invalid_operation');
    if(environment==='qa') {
      if(action!=='check')fail('qa_read_only');
      assert.ok(process.env.CLIMBING_INGEST_API_PASSWORD);
      process.env.DATABASE_URL=`postgres://climbing_api:${encodeURIComponent(process.env.CLIMBING_INGEST_API_PASSWORD)}@db:5432/climbing_guide_ingest`;
    } else process.env.DATABASE_URL=(await readFile('/run/secrets/api-database-url','utf8')).trim();
    ({pool}=await import('/app/apps/api/dist/db.js'));
    const {config}=await import('/app/apps/api/dist/config.js');
    if(config.TOPO_RECORD_PIPELINE_ENABLED!=='true')fail('pipeline_disabled');
    const native=await import('/app/apps/api/dist/topoRecordStore.js');
    const {enumerateTopoUnits}=await import('/app/apps/api/dist/topoRecords.js');
    const {evidenceHash}=await import('/app/apps/api/dist/evidenceReviewStore.js');
    const {lockDocument}=await import('/app/apps/api/dist/documentReview.js');
    console.log(JSON.stringify(await runSealedSourceJob({pool,...native,enumerateTopoUnits,evidenceHash,lockDocument},
      {environment,action})));
  } catch(error) {
    console.error(JSON.stringify({phase:'sealed_source_machine_job_failed',type:error.name,
      code:error.code??null,reviewWrites:0,approvalsCreated:0,catalogProposalWrites:0}));
    process.exitCode=1;
  } finally {clearTimeout(timer);await pool?.end();}
}
