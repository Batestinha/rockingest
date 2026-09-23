import { evidenceHash } from "./evidenceReviewStore.js";

export interface ReviewPageEvidence {
  pageNumber: number;
  pageKey?: string | null;
  sourceUrl?: string | null;
  text: string | null;
  artifact: unknown;
  extractionVersion: string;
}

export function pageEvidenceSha256(page: ReviewPageEvidence): string {
  return evidenceHash({pageNumber:page.pageNumber,pageKey:page.pageKey??null,
    sourceUrl:page.sourceUrl??null,text:page.text,artifact:page.artifact,
    extractionVersion:page.extractionVersion});
}

export function proposedOutputSha256(facts: readonly Record<string,unknown>[]): string {
  return evidenceHash(facts.map(({proposalStatus: _status,...fact})=>fact));
}
