const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? (import.meta.env.DEV ? "http://localhost:4100" : "");

export function apiUrl(path: string): string {
  return `${API_BASE_URL}${path}`;
}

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
  sourceDocument: {
    id: string;
    originalFilename: string;
    mediaType: string;
    status: string;
  };
  sourcePage?: {
    id: string;
    pageNumber: number;
    imageUrl?: string | null;
    textPreview: string;
    artifact: SourcePage["artifact"];
  } | null;
  reviewDecisions: Array<{
    id: string;
    decision: string;
    editedPayload?: unknown;
    notes?: string | null;
    createdAt: string;
    reviewer?: {
      id: string;
      displayName: string;
      email?: string | null;
    } | null;
  }>;
}

export interface StructuredExtractionResult {
  provider: string;
  model?: string;
  promptVersion: string;
  candidates: unknown[];
  confidence?: number;
  warnings: string[];
}

export interface RuntimeSettingsResponse {
  settings: Array<{
    key: string;
    valueJson: unknown;
    sensitivity: "plain" | "secret";
    description?: string | null;
    importedFromEnvAt?: string | null;
    updatedAt: string;
  }>;
  effective: {
    llm: {
      provider: string;
      openAiModel: string;
      openAiApiKey?: string;
      geminiApiKey?: string;
      anthropicApiKey?: string;
    };
    worker: {
      llmAssistMode: string;
      llmMaxPagesPerRun: number;
      llmMinDeterministicConfidence: number;
      llmRequestTimeoutSeconds: number;
      llmIncludeImages: boolean;
    };
  };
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

export async function fetchCandidates(input: {
  state?: string;
  type?: string;
  extractionSource?: string;
  documentId?: string;
  limit?: number;
} = {}): Promise<CandidateEntity[]> {
  const params = new URLSearchParams({
    state: input.state ?? "pending"
  });
  if (input.type) {
    params.set("type", input.type);
  }
  if (input.extractionSource) {
    params.set("extractionSource", input.extractionSource);
  }
  if (input.documentId) {
    params.set("documentId", input.documentId);
  }
  if (input.limit) {
    params.set("limit", String(input.limit));
  }

  const body = await requestJson<{ candidates: CandidateEntity[] }>(
    `/api/candidates?${params.toString()}`
  );
  return body.candidates;
}

export async function reviewCandidate(input: {
  candidateId: string;
  reviewerName: string;
  reviewerEmail?: string;
  decision: "approved" | "edited" | "rejected" | "needs_more_context" | "merged";
  editedPayload?: unknown;
  notes?: string;
}): Promise<void> {
  await requestJson(`/api/candidates/${input.candidateId}/review`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      reviewerName: input.reviewerName,
      reviewerEmail: input.reviewerEmail,
      decision: input.decision,
      editedPayload: input.editedPayload,
      notes: input.notes
    })
  });
}

export async function repairCandidate(input: {
  candidateId: string;
  includeImage?: boolean;
}): Promise<StructuredExtractionResult> {
  const body = await requestJson<{ result: StructuredExtractionResult }>(
    `/api/candidates/${input.candidateId}/repair`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        includeImage: input.includeImage ?? true
      })
    }
  );
  return body.result;
}

export async function extractSourcePage(input: {
  sourcePageId: string;
  task?: string;
  includeImage?: boolean;
  writeCandidates?: boolean;
}): Promise<{ result: StructuredExtractionResult; insertedCandidateIds: string[] }> {
  return requestJson(`/api/source-pages/${input.sourcePageId}/extract`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      task: input.task,
      includeImage: input.includeImage ?? true,
      writeCandidates: input.writeCandidates ?? false
    })
  });
}

export async function fetchRuntimeSettings(): Promise<RuntimeSettingsResponse> {
  return requestJson("/api/runtime-settings");
}

export async function updateRuntimeSetting(input: {
  key: string;
  value: unknown;
  sensitivity?: "plain" | "secret";
  description?: string;
}): Promise<RuntimeSettingsResponse["effective"]> {
  const body = await requestJson<{ effective: RuntimeSettingsResponse["effective"] }>(
    `/api/runtime-settings/${encodeURIComponent(input.key)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        value: input.value,
        sensitivity: input.sensitivity ?? "plain",
        description: input.description
      })
    }
  );
  return body.effective;
}
