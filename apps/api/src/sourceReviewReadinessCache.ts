import { z } from "zod";
import type { EvidencePool } from "./evidenceReviewStore.js";
import { finishSourceReviewReadiness, sourceReviewReadinessPage, type SourceReviewReadiness,
  type SourceReviewReadinessCursor, type SourceReviewReadinessPage } from "./reconciliationCoordinator.js";

export interface SourceReadinessSnapshot {
  status: "current" | "truncated" | "unavailable";
  sources: SourceReviewReadiness[];
  computedAt: number;
  expiresAt: number;
  errorCode?: "readiness_unavailable" | "readiness_overloaded" | "readiness_expired" | "readiness_invalidated";
}
export interface SourceReadinessCacheOptions {
  ttlMs?: number;
  maxEntries?: number;
  maxConcurrentLoads?: number;
  passTtlMs?: number;
  now?: () => number;
  load?: (sourceIds: string[]) => Promise<SourceReviewReadiness[]>;
  loadPage?: (sourceIds: string[], cursor?: SourceReviewReadinessCursor) => Promise<SourceReviewReadinessPage>;
}
interface Progress { cursor: SourceReviewReadinessCursor; sources: SourceReviewReadiness[]; expiresAt: number }
interface Entry { ids: string[]; expiresAt: number; pending: boolean; promise: Promise<SourceReadinessSnapshot>; progress?: Progress }
const SourceIds = z.array(z.string().uuid()).max(100);
function incomplete(sourceDocumentId: string): SourceReviewReadiness {
  return { sourceDocumentId, totalSubjects: 0, checkedSubjects: 0, currentApproved: 0, pending: 0, stale: 0, blocked: 0,
    unclusteredCandidates: 0, truncated: true, complete: false, currentApprovedPublishable: 0, pendingPublication: 0,
    submitted: 0, publicationComplete: false, pendingEvidenceImports: 0, uninterpretedEvidenceItems: 0 };
}
function conservative(row: SourceReviewReadiness): SourceReviewReadiness {
  const complete = row.complete && !row.truncated && row.checkedSubjects === row.totalSubjects &&
    row.pending === 0 && row.stale === 0 && row.blocked === 0 && row.unclusteredCandidates === 0 &&
    row.pendingEvidenceImports === 0 && row.uninterpretedEvidenceItems === 0;
  return { ...row, complete, publicationComplete: complete && row.publicationComplete && row.pendingPublication === 0 };
}

/** Dashboard convenience only. Publication and mutations must use exact uncached stamp checks. */
export function createSourceReviewReadinessCache(pool: EvidencePool, options: SourceReadinessCacheOptions = {}) {
  const now = options.now ?? Date.now;
  const ttlMs = Math.max(0, Math.min(10_000, Math.trunc(options.ttlMs ?? 10_000)));
  const maxEntries = Math.max(1, Math.min(256, Math.trunc(options.maxEntries ?? 64)));
  const maxConcurrent = Math.max(1, Math.min(8, Math.trunc(options.maxConcurrentLoads ?? 2)));
  const passTtlMs = Math.max(1_000, Math.min(300_000, Math.trunc(options.passTtlMs ?? 120_000)));
  const entries = new Map<string, Entry>(); let activeLoads = 0;
  const loadPage = options.loadPage ?? (async (ids: string[], cursor?: SourceReviewReadinessCursor) => {
    const client = await pool.connect();
    try { return await sourceReviewReadinessPage(client, ids, cursor); } finally { client.release(); }
  });
  const unavailable = (ids: string[], started: number, errorCode: NonNullable<SourceReadinessSnapshot["errorCode"]>): SourceReadinessSnapshot => ({
    status: "unavailable", sources: ids.map(incomplete), computedAt: started, expiresAt: now() + Math.min(ttlMs, 1_000), errorCode
  });
  return {
    async get(sourceDocumentIds: readonly string[]): Promise<SourceReadinessSnapshot> {
      const ids = [...new Set(SourceIds.parse(sourceDocumentIds))].sort();
      const key = JSON.stringify(ids); const started = now();
      const existing = entries.get(key);
      if (existing && (existing.pending || existing.expiresAt > started)) return structuredClone(await existing.promise);
      const previous = existing?.progress && existing.progress.expiresAt > started ? existing.progress : undefined;
      if (existing) entries.delete(key);
      for (const [cacheKey, entry] of entries) if (!entry.pending && entry.expiresAt <= started && (!entry.progress || entry.progress.expiresAt <= started)) entries.delete(cacheKey);
      if (activeLoads >= maxConcurrent) return unavailable(ids, started, "readiness_overloaded");
      while (entries.size >= maxEntries) {
        const removable = [...entries].find(([, entry]) => !entry.pending);
        if (!removable) return unavailable(ids, started, "readiness_overloaded");
        entries.delete(removable[0]);
      }
      activeLoads += 1;
      const entry: Entry = { ids, pending: true, expiresAt: started + ttlMs, promise: Promise.resolve(unavailable(ids, started, "readiness_unavailable")) };
      entries.set(key, entry);
      entry.promise = (async (): Promise<SourceReadinessSnapshot> => {
        try {
          const page = options.load ? undefined : await loadPage(ids, previous?.cursor);
          const rows = page?.sources ?? await options.load!(ids);
          if (entries.get(key) !== entry) return unavailable(ids, started, "readiness_invalidated");
          if (ttlMs > 0 && now() >= started + ttlMs) return unavailable(ids, started, "readiness_expired");
          if (previous && previous.expiresAt <= now()) return unavailable(ids, started, "readiness_expired");
          let accumulated = rows;
          if (page && previous && !page.restarted) {
            if (page.generationSha256 !== previous.cursor.generationSha256) return unavailable(ids, started, "readiness_invalidated");
            const prior = new Map(previous.sources.map((row) => [row.sourceDocumentId, row]));
            accumulated = rows.map((row) => {
              const before = prior.get(row.sourceDocumentId); if (!before) return row;
              const next = { ...row };
              for (const count of ["checkedSubjects", "currentApproved", "pending", "stale", "blocked", "currentApprovedPublishable", "pendingPublication", "submitted"] as const) next[count] += before[count];
              return finishSourceReviewReadiness(next);
            });
          }
          const byId = new Map(accumulated.map((row) => [row.sourceDocumentId, row]));
          const missing = ids.some((id) => !byId.has(id));
          const sources = ids.map((id) => byId.has(id) ? conservative(byId.get(id)!) : incomplete(id));
          if (page?.nextAfterSubjectId && !missing) {
            entry.progress = { cursor: { generationSha256: page.generationSha256, afterSubjectId: page.nextAfterSubjectId }, sources,
              expiresAt: previous && !page.restarted ? previous.expiresAt : started + passTtlMs };
          }
          return { status: missing ? "unavailable" : sources.some((source) => source.truncated) ? "truncated" : "current", sources,
            computedAt: started, expiresAt: started + (entry.progress ? Math.min(ttlMs, 1_000) : ttlMs), ...(missing ? { errorCode: "readiness_unavailable" as const } : {}) };
        } catch { return unavailable(ids, started, "readiness_unavailable"); }
        finally { activeLoads -= 1; entry.pending = false; }
      })().then((snapshot) => { entry.expiresAt = snapshot.expiresAt; return snapshot; });
      return structuredClone(await entry.promise);
    },
    invalidate(sourceDocumentIds?: readonly string[]): void {
      if (!sourceDocumentIds) { entries.clear(); return; }
      const ids = new Set(SourceIds.parse(sourceDocumentIds));
      for (const [key, entry] of entries) if (entry.ids.some((id) => ids.has(id))) entries.delete(key);
    }
  };
}
