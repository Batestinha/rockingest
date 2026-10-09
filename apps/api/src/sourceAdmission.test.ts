import assert from 'node:assert/strict';
import test from 'node:test';
import {projectSourceAdmission} from './sourceAdmission.js';
test('capacity starvation preserves the actual memory requirement and waiting age',()=>{
  const now=Date.parse('2026-10-09T10:00:00Z');
  const sample={schemaVersion:'topomare.work-admission.v1',observedAt:new Date(now).toISOString(),jobs:[{
    job:'rockingest-ingestion',serviceClass:'foreground',queuedAt:'2026-10-09T08:00:00Z',code:'memory_capacity',
    retryAt:null,starved:true,capacity:{availableMiB:3000,requiredMiB:3072,workerMiB:1536,hostReserveMiB:1536,unusedActiveReservationMiB:0}}]};
  const value=projectSourceAdmission(sample,{'rockingest-ingestion':'Extraction'},now);
  assert.equal(value[0]?.reason,'memory_capacity');assert.equal(value[0]?.starved,true);
  assert.equal(value[0]?.retryAt,null);
  assert.equal(value[0]?.capacity?.requiredMiB,3072);
  assert.deepEqual(projectSourceAdmission(sample,{'rockingest-runtime-review':'Fact checks'},now),[]);
  assert.deepEqual(projectSourceAdmission(sample,{'rockingest-ingestion':'Extraction'},now+120001),[]);
  assert.deepEqual(projectSourceAdmission({...sample,unexpected:'credential'}, {'rockingest-ingestion':'Extraction'},now),[]);
});
