import assert from 'node:assert/strict';
import test from 'node:test';
import {projectSourceAdmission,projectSourceCapacityWindows} from './sourceAdmission.js';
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

test('capacity clock needs fresh history for every relevant worker and retains past pauses after resumption',()=>{
  const now=1_800_000;
  const jobs={'rockingest-runtime-review':'Fact checks','rockingest-candidate-review':'Fact checks'};
  const sample={schemaVersion:'topomare.work-admission.v1',observedAt:new Date(now).toISOString(),
    activeJobs:['rockingest-runtime-review','rockingest-candidate-review'],jobs:[],
    capacityWindows:{'rockingest-runtime-review':[[100,200],[180,300]],'rockingest-candidate-review':[[150,250]]}};
  assert.deepEqual(projectSourceCapacityWindows(sample,jobs,now),{'Fact checks':[[150,250]]});
  assert.deepEqual(projectSourceCapacityWindows({...sample,capacityWindows:{'rockingest-runtime-review':[[100,300]]}},jobs,now),
    {'Fact checks':[]},'One worker with no measured pause prevents whole-stage credit');
  assert.deepEqual(projectSourceCapacityWindows(sample,jobs,now+120001),{});
  assert.deepEqual(projectSourceCapacityWindows({...sample,activeJobs:undefined},jobs,now),{});
  assert.deepEqual(projectSourceCapacityWindows({...sample,capacityWindows:{'rockingest-runtime-review':[[100,now+1]]}},jobs,now),{'Fact checks':[]});
});

test('a global discovery gate preserves measured waits without inventing a queued source job',()=>{
  const now=1_800_000,jobs={'rockingest-preparation':'Preparation'};
  const sample={schemaVersion:'topomare.work-admission.v1',observedAt:new Date(now).toISOString(),
    jobs:[],activeJobs:[],capacityBlockedJobs:['rockingest-preparation'],
    capacityWindows:{'rockingest-preparation':[[now-120_000,now]]}};
  assert.deepEqual(projectSourceAdmission(sample,jobs,now),[]);
  assert.deepEqual(projectSourceCapacityWindows(sample,jobs,now),{Preparation:[[now-120_000,now]]});
  assert.deepEqual(projectSourceCapacityWindows({...sample,capacityWindows:{}},jobs,now),{Preparation:[]},
    'A blocked role alone supplies no measured time');
  assert.deepEqual(projectSourceCapacityWindows(sample,jobs,now+120001),{});
  assert.deepEqual(projectSourceCapacityWindows({...sample,capacityBlockedJobs:[]},jobs,now),{Preparation:[[now-120_000,now]]},
    'Measured history survives the end of the admission block');
});

test('measured waits survive an empty admission handoff without inventing current work',()=>{
  const now=1_800_000,jobs={'rockingest-runtime-review':'Page checks'};
  const sample={schemaVersion:'topomare.work-admission.v1',observedAt:new Date(now).toISOString(),
    jobs:[],activeJobs:['rockingest-preparation'],capacityBlockedJobs:[],
    capacityWindows:{'rockingest-runtime-review':[[now-700_000,now-60_000]]}};
  assert.deepEqual(projectSourceAdmission(sample,jobs,now),[]);
  assert.deepEqual(projectSourceCapacityWindows(sample,jobs,now),{'Page checks':[[now-700_000,now-60_000]]});
  assert.deepEqual(projectSourceCapacityWindows(sample,{},now),{},'An ineligible source clock receives no history');
  assert.deepEqual(projectSourceCapacityWindows(sample,{'rockingest-candidate-review':'Fact checks'},now),{'Fact checks':[]},
    'Another role does not inherit the history');
});
