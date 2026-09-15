import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import type { EvidencePool } from "./evidenceReviewStore.js";
import type { SourceReviewReadiness, SourceReviewReadinessCursor, SourceReviewReadinessPage } from "./reconciliationCoordinator.js";
import { createSourceReviewReadinessCache } from "./sourceReviewReadinessCache.js";

const unusedPool = {} as EvidencePool;
function ready(sourceDocumentId: string): SourceReviewReadiness {
  return { sourceDocumentId, totalSubjects: 1, checkedSubjects: 1, currentApproved: 1, pending: 0, stale: 0, blocked: 0, unclusteredCandidates: 0,
    truncated: false, complete: true, currentApprovedPublishable: 1, pendingPublication: 0, submitted: 1, publicationComplete: true,
    pendingEvidenceImports: 0, uninterpretedEvidenceItems: 0 };
}
function deferred<T>() {
  let resolve!: (value: T) => void; let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
test("equivalent source sets share one pending load and callers cannot mutate cached readiness", async () => {
  const a = randomUUID(); const b = randomUUID(); const pending = deferred<SourceReviewReadiness[]>(); let calls = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { now: () => 0, load: async () => { calls += 1; return pending.promise; } });
  const first = cache.get([a, b]); const second = cache.get([b, a, a]);
  assert.equal(calls, 1); pending.resolve([ready(a), ready(b)]);
  const result = await first; await second; result.sources[0]!.complete = false;
  assert.equal((await cache.get([a, b])).sources[0]!.complete, true); assert.equal(calls, 1);
});
test("successful results expire within ten seconds and a failed refresh cannot reuse old complete counts", async () => {
  const id = randomUUID(); let time = 0; let calls = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { ttlMs: 60_000, now: () => time, load: async () => { calls += 1; if (calls > 1) throw new Error("private database detail"); return [ready(id)]; } });
  assert.equal((await cache.get([id])).expiresAt, 10_000);
  time = 9_999; assert.equal((await cache.get([id])).status, "current"); assert.equal(calls, 1);
  time = 10_000; const failed = await cache.get([id]);
  assert.equal(calls, 2); assert.equal(failed.status, "unavailable"); assert.equal(failed.sources[0]!.complete, false);
  assert.equal(failed.sources[0]!.publicationComplete, false); assert.ok(!JSON.stringify(failed).includes("private database detail"));
});
test("missing rows and truncated source inspection remain incomplete even if a loader claims completion", async () => {
  const a = randomUUID(); const b = randomUUID();
  const cache = createSourceReviewReadinessCache(unusedPool, { load: async () => [{ ...ready(a), truncated: true, totalSubjects: 501, checkedSubjects: 500 }] });
  const result = await cache.get([a, b]); assert.equal(result.status, "unavailable");
  assert.ok(result.sources.every((source) => !source.complete && !source.publicationComplete));
});
test("invalidation prevents an in-flight result from repopulating the cache", async () => {
  const id = randomUUID(); const pending = deferred<SourceReviewReadiness[]>(); let calls = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { load: async () => { calls += 1; return calls === 1 ? pending.promise : [ready(id)]; } });
  const first = cache.get([id]); cache.invalidate([id]); pending.resolve([ready(id)]);
  assert.equal((await first).errorCode, "readiness_invalidated");
  assert.equal((await cache.get([id])).status, "current"); assert.equal(calls, 2);
});
test("slow and excess concurrent loads return conservative results within fixed cache capacity", async () => {
  const a = randomUUID(); const b = randomUUID(); const pending = deferred<SourceReviewReadiness[]>(); let time = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { now: () => time, maxEntries: 1, maxConcurrentLoads: 1, load: async () => pending.promise });
  const first = cache.get([a]); const overloaded = await cache.get([b]);
  assert.equal(overloaded.errorCode, "readiness_overloaded"); assert.equal(overloaded.sources[0]!.complete, false);
  time = 10_001; pending.resolve([ready(a)]);
  const expired = await first; assert.equal(expired.errorCode, "readiness_expired"); assert.equal(expired.sources[0]!.complete, false);
});

function page(id: string, count: number, afterSubjectId: string | null, generationSha256 = "a".repeat(64), restarted = false): SourceReviewReadinessPage {
  return { sources: [{ ...ready(id), totalSubjects: 1200, checkedSubjects: count, currentApproved: count, currentApprovedPublishable: count,
    submitted: count, truncated: count < 1200, complete: count === 1200, publicationComplete: count === 1200 }], generationSha256, nextAfterSubjectId: afterSubjectId, restarted };
}
test("bounded continuation finishes a 1200-subject source without adding totals twice", async () => {
  const id = randomUUID(); const firstCursor = randomUUID(); const secondCursor = randomUUID(); let time = 0;
  const requests: Array<SourceReviewReadinessCursor | undefined> = [];
  const cache = createSourceReviewReadinessCache(unusedPool, { now: () => time, loadPage: async (_ids, cursor) => {
    requests.push(cursor); return requests.length === 1 ? page(id, 500, firstCursor) : requests.length === 2 ? page(id, 500, secondCursor) : page(id, 200, null);
  } });
  let result = await cache.get([id]); assert.equal(result.status, "truncated"); assert.equal(result.sources[0]!.complete, false);
  assert.equal(result.expiresAt, 1000);
  time = 1000; result = await cache.get([id]); assert.equal(result.sources[0]!.checkedSubjects, 1000); assert.equal(result.sources[0]!.totalSubjects, 1200);
  time = 2000; result = await cache.get([id]); assert.equal(result.status, "current"); assert.equal(result.sources[0]!.complete, true);
  assert.equal(result.sources[0]!.currentApproved, 1200); assert.equal(result.sources[0]!.submitted, 1200); assert.equal(result.sources[0]!.publicationComplete, true);
  assert.deepEqual(requests, [undefined, { generationSha256: "a".repeat(64), afterSubjectId: firstCursor }, { generationSha256: "a".repeat(64), afterSubjectId: secondCursor }]);
});
test("a changed evidence generation restarts accumulated counts", async () => {
  const id = randomUUID(); let calls = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { ttlMs: 0, loadPage: async () => {
    calls += 1; return calls === 1 ? page(id, 500, randomUUID()) : page(id, 200, randomUUID(), "b".repeat(64), true);
  } });
  await cache.get([id]); const changed = await cache.get([id]);
  assert.equal(changed.sources[0]!.checkedSubjects, 200); assert.equal(changed.sources[0]!.complete, false);
});
test("failed, expired and explicitly invalidated continuations cannot reuse earlier approval counts", async () => {
  for (const interruption of ["failure", "expiry", "invalidation"] as const) {
    const id = randomUUID(); let time = 0; let calls = 0; const cursors: Array<SourceReviewReadinessCursor | undefined> = [];
    const cache = createSourceReviewReadinessCache(unusedPool, { ttlMs: 0, passTtlMs: 1000, now: () => time, loadPage: async (_ids, cursor) => {
      calls += 1; cursors.push(cursor);
      if (interruption === "failure" && calls === 2) throw new Error("Concurrent source change");
      return page(id, 500, randomUUID());
    } });
    await cache.get([id]);
    if (interruption === "expiry") time = 1001;
    if (interruption === "invalidation") cache.invalidate([id]);
    const next = await cache.get([id]);
    if (interruption === "failure") {
      assert.equal(next.status, "unavailable"); time = 1001; assert.equal((await cache.get([id])).sources[0]!.checkedSubjects, 500); assert.equal(cursors[2], undefined);
    } else { assert.equal(next.sources[0]!.checkedSubjects, 500); assert.equal(cursors[1], undefined); }
  }
});
test("concurrent continuation callers coalesce and generation mismatches fail conservatively", async () => {
  const id = randomUUID(); const pending = deferred<SourceReviewReadinessPage>(); let calls = 0;
  const cache = createSourceReviewReadinessCache(unusedPool, { ttlMs: 0, loadPage: async () => { calls += 1; return calls === 1 ? page(id, 500, randomUUID()) : pending.promise; } });
  await cache.get([id]); const first = cache.get([id]); const second = cache.get([id]); assert.equal(calls, 2);
  pending.resolve(page(id, 700, null, "b".repeat(64)));
  assert.equal((await first).errorCode, "readiness_invalidated"); assert.equal((await second).sources[0]!.complete, false);
});
