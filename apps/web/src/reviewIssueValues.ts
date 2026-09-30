import { CandidatePayloadSchema } from '@topomare/rockingest-core';

export function editableReviewFact(value: unknown) {
  const parsed = CandidatePayloadSchema.safeParse(value);
  return parsed.success ? parsed.data : undefined;
}

/** Repair expectations are evidence, not a payload accepted by the editor. */
export function reviewFactEditorValue(suggested: unknown, current: unknown, candidate: unknown) {
  return editableReviewFact(suggested) ?? editableReviewFact(current) ?? editableReviewFact(candidate);
}
