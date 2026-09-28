import { evidenceHash } from './evidenceReviewStore.js';

/** Request-local lookup; preserve the first candidate in the supplied order. */
export function indexCandidatePayloads<T extends { id: string; raw_payload: unknown }>(candidates: readonly T[]) {
  const firstByHash = new Map<string, string>();
  for (const candidate of candidates) {
    const hash = evidenceHash(candidate.raw_payload);
    if (!firstByHash.has(hash)) firstByHash.set(hash, candidate.id);
  }
  return (payload: unknown): string | undefined => firstByHash.get(evidenceHash(payload));
}
