const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:4100";

export interface SourceDocument {
  id: string;
  originalFilename: string;
  mediaType: string;
  sha256: string;
  sourceRights: string;
  status: string;
  pageCount: number;
  candidateCount: number;
  createdAt: string;
  updatedAt: string;
  ingestionRuns: Array<{
    id: string;
    status: string;
    createdAt: string;
    startedAt?: string | null;
    completedAt?: string | null;
    errorMessage?: string | null;
  }>;
}

export interface SourcePage {
  id: string;
  sourceDocumentId: string;
  pageNumber: number;
  width?: number | null;
  height?: number | null;
  imageUrl?: string | null;
  textPreview: string;
  artifact: {
    parser?: string;
    mode?: string;
    confidence?: number;
    textBlocks?: unknown[];
    warnings?: string[];
  };
  createdAt: string;
}

export interface CandidateEntity {
  id: string;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  entityType: string;
  displayName?: string | null;
  rawPayload: unknown;
  normalizedPayload: unknown;
  sourceCitations: unknown[];
  confidence?: number | null;
  reviewState: string;
  createdAt: string;
  updatedAt: string;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${body}`);
  }

  return (await response.json()) as T;
}

export async function fetchDocuments(): Promise<SourceDocument[]> {
  const body = await requestJson<{ documents: SourceDocument[] }>("/api/documents");
  return body.documents;
}

export async function fetchDocumentPages(documentId: string): Promise<SourcePage[]> {
  const body = await requestJson<{ pages: SourcePage[] }>(`/api/documents/${documentId}/pages`);
  return body.pages;
}

export async function uploadDocument(file: File): Promise<void> {
  const data = new FormData();
  data.append("file", file);
  await requestJson("/api/documents", {
    method: "POST",
    body: data
  });
}

export async function fetchCandidates(state = "pending"): Promise<CandidateEntity[]> {
  const body = await requestJson<{ candidates: CandidateEntity[] }>(
    `/api/candidates?state=${encodeURIComponent(state)}`
  );
  return body.candidates;
}

export async function reviewCandidate(input: {
  candidateId: string;
  reviewerName: string;
  decision: "approved" | "edited" | "rejected" | "needs_more_context" | "merged";
  notes?: string;
}): Promise<void> {
  await requestJson(`/api/candidates/${input.candidateId}/review`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      reviewerName: input.reviewerName,
      decision: input.decision,
      notes: input.notes
    })
  });
}
