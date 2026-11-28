import assert from "node:assert/strict";
import test from "node:test";
import {pendingHeavyWork} from "../../ops/production/engine-pending-work.mjs";

const database=(present,rows,seen=[])=>({query:async sql=>{seen.push(sql);
  return sql.startsWith("SELECT to_regclass")?{rows:[{present}]}:{rows};}});

test("engine queues are read from their partial indexes, never as one aggregate over all history",async()=>{
  const seen=[];
  await pendingHeavyWork(database(true,[],seen));
  const workflows=seen.find(sql=>sql.includes("WITH queues"));
  assert.match(workflows,/status IN \('ENQUEUED','PENDING'\)/);
  assert.match(workflows,/status='DELAYED'/);
  assert.match(workflows,/completed_at>/,"completions are bounded to recent ones");
  assert.doesNotMatch(workflows,/FILTER\(WHERE status/);
});

test("historical jobs are blocked and can never request host workers",async()=>{
  const rows=[{queue_name:"capture",queued:2,blocked:1,oldest:"2026-11-09T10:00:00Z",completed:"2026-11-09T09:00:00Z"}];
  const jobs=await pendingHeavyWork(database(true,rows));
  assert.deepEqual(jobs["rockingest-capture"].background,{queued:0,active:0,blocked:3,oldestQueuedAt:"2026-11-09T10:00:00Z",
    blockedReason:"ingestion_scheduler_retired",retryAt:null});
  assert.equal(jobs["rockingest-capture"].lastCompletedAt,"2026-11-09T09:00:00Z");
  for(const job of Object.values(jobs))assert.equal(job.background.queued+job.foreground.queued,0);
});

test("a fresh workspace has no historical workflow table",async()=>{
  const seen=[];
  const jobs=await pendingHeavyWork(database(false,[],seen));
  assert.equal(seen.length,1);
  assert.equal(jobs["rockingest-capture"].background.blocked,0);
});
