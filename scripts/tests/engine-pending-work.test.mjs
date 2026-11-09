import assert from "node:assert/strict";
import test from "node:test";
import {pendingHeavyWork} from "../../ops/production/engine-pending-work.mjs";

const database=(paused,rows,seen=[])=>({query:async sql=>{seen.push(sql);
  return sql.startsWith("SELECT paused")?{rows:[{paused}]}:{rows};}});

test("engine queues are read from their partial indexes, never as one aggregate over all history",async()=>{
  const seen=[];
  await pendingHeavyWork(database(false,[],seen));
  const workflows=seen.find(sql=>sql.includes("dbos.workflow_status"));
  assert.match(workflows,/status IN \('ENQUEUED','PENDING'\)/);
  assert.match(workflows,/status='DELAYED'/);
  assert.match(workflows,/completed_at>/,"completions are bounded to recent ones");
  assert.doesNotMatch(workflows,/FILTER\(WHERE status/);
});

test("queued, retrying and paused work keep their meaning",async()=>{
  const rows=[{queue_name:"capture",queued:2,blocked:1,oldest:"2026-11-09T10:00:00Z",retry:"2026-11-09T11:00:00Z",completed:"2026-11-09T09:00:00Z"},
    {queue_name:"extract",queued:0,blocked:0,oldest:null,retry:null,completed:null}];
  const running=await pendingHeavyWork(database(false,rows));
  assert.deepEqual(running["rockingest-capture"].background,{queued:2,active:0,blocked:1,oldestQueuedAt:"2026-11-09T10:00:00Z",
    blockedReason:"retry_backoff",retryAt:"2026-11-09T11:00:00Z"});
  assert.equal(running["rockingest-capture"].lastCompletedAt,"2026-11-09T09:00:00Z");
  assert.equal(running["rockingest-runtime-review"].background.blockedReason,null);
  const paused=await pendingHeavyWork(database(true,rows));
  assert.deepEqual(paused["rockingest-capture"].background,{queued:0,active:0,blocked:3,oldestQueuedAt:"2026-11-09T10:00:00Z",
    blockedReason:"administrative_pause",retryAt:"2026-11-09T11:00:00Z"});
  assert.equal(paused["rockingest-runtime-review"].background.blockedReason,"administrative_pause");
});
