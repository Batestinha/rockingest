import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import type { EvidencePool } from "./evidenceReviewStore.js";
import type { SourceReviewReadiness } from "./reconciliationCoordinator.js";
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
