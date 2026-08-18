import { z } from "zod";

const UuidSchema = z.string().uuid();
const IsoDateSchema = z.string().datetime({ offset: true });
const VisibilitySchema = z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]);

export const SessionSchema = z.object({
  authenticated: z.literal(true),
  user: z.object({ id: UuidSchema, displayName: z.string().min(1) }).strict()
}).strict();

export const SubmissionAuthorizationSchema = z.object({
  schemaVersion: z.literal(1),
  authorized: z.literal(true),
  applicationKey: z.literal("climbing-ingest"),
  permissionKey: z.literal("climbing_ingest.submit"),
  topomareUserId: UuidSchema,
  accountStatus: z.literal("ACTIVE")
}).strict();

const SourceDocumentSchema = z.object({
  id: UuidSchema,
  originalFilename: z.string().min(1),
  mediaType: z.string().min(1),
  status: z.string().min(1)
}).strict();

const SourcePageSchema = z.object({
  id: UuidSchema,
  pageNumber: z.number().int().positive(),
  imageUrl: z.string().nullable(),
  textPreview: z.string(),
  artifact: z.unknown()
}).strict();

const ReviewCandidateSchema = z.object({
  id: UuidSchema,
  sourceDocumentId: UuidSchema,
  sourcePageId: UuidSchema.nullable(),
  entityType: z.string().min(1),
  displayName: z.string().nullable(),
  rawPayload: z.unknown(),
  normalizedPayload: z.unknown(),
  sourceCitations: z.array(z.unknown()),
  confidence: z.number().nullable(),
  reviewState: z.string().min(1),
  sourceDocument: SourceDocumentSchema,
  sourcePage: SourcePageSchema.nullable()
}).strict();

export const ReviewProposalSchema = z.object({
  id: UuidSchema,
  candidateId: UuidSchema,
  status: z.enum(["proposed", "applied", "refused", "blocked"]),
  requestedDecision: z.string().min(1),
  appliedDecision: z.string().nullable(),
  proposedDecision: z.unknown(),
  editedPayload: z.unknown().nullable(),
  rationale: z.string(),
  checkedCitations: z.boolean(),
  riskClass: z.enum(["low", "medium", "high"]),
  requiresHuman: z.boolean(),
  confidence: z.number().nullable(),
  safetyReport: z.unknown(),
  reviewerName: z.string().min(1),
  reviewerEmail: z.string().nullable(),
  refusalAction: z.string().nullable(),
  refusalPrompt: z.string().nullable(),
  createdAt: IsoDateSchema,
  finalizedAt: IsoDateSchema.nullable(),
  candidate: ReviewCandidateSchema
}).strict();

export const ReviewProposalPageSchema = z.object({
  proposals: z.array(ReviewProposalSchema),
  pagination: z.object({
    limit: z.number().int().positive(),
    offset: z.number().int().nonnegative(),
    total: z.number().int().nonnegative()
  }).strict()
}).strict();

const CatalogBreadcrumbSchema = z.object({
  id: UuidSchema,
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "BOULDER"]),
  name: z.string().min(1)
}).strict();

export const CatalogSearchResultSchema = z.object({
  id: UuidSchema,
  entityKind: z.enum(["PLACE", "PROBLEM"]),
  placeKind: z.enum(["REGION", "AREA", "CRAG", "SECTOR", "BOULDER"]).optional(),
  name: z.string().min(1),
  parentId: UuidSchema.optional(),
  ancestors: z.array(CatalogBreadcrumbSchema),
  gradeSystem: z.string().min(1).optional(),
  gradeValue: z.string().min(1).optional(),
  summary: z.string().min(1).optional(),
  visibility: VisibilitySchema,
  version: z.number().int().positive(),
  updatedAt: IsoDateSchema,
  rank: z.number().nonnegative()
}).strict();

const CatalogSearchPageSchema = z.object({
  results: z.array(CatalogSearchResultSchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative()
}).strict();

const CatalogSubmissionSchema = z.object({
  snapshotId: UuidSchema,
  centralProposalId: UuidSchema,
  centralState: z.enum([
    "SUBMITTED",
    "IN_REVIEW",
    "CHANGES_REQUESTED",
    "ACCEPTED",
    "REJECTED",
    "WITHDRAWN"
  ]),
  envelopeSha256: z.string().regex(/^[a-f0-9]{64}$/u),
  replayed: z.boolean()
}).strict();

export type Session = z.infer<typeof SessionSchema>;
export type ReviewProposal = z.infer<typeof ReviewProposalSchema>;
export type ReviewProposalPage = z.infer<typeof ReviewProposalPageSchema>;
export type CatalogSearchResult = z.infer<typeof CatalogSearchResultSchema>;
export type CatalogSubmission = z.infer<typeof CatalogSubmissionSchema>;
export type Visibility = z.infer<typeof VisibilitySchema>;

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

function csrfToken(): string {
  const matches = document.cookie.split(";").flatMap((part) => {
    const trimmed = part.trim();
    const separator = trimmed.indexOf("=");
    if (separator <= 0 || trimmed.slice(0, separator) !== "__Host-topomare-csrf") return [];
    try {
      return [decodeURIComponent(trimmed.slice(separator + 1))];
    } catch {
      return [];
    }
  });
  if (matches.length !== 1 || !matches[0]) {
    throw new ApiError(403, "csrf_cookie_missing", "The browser session CSRF cookie is missing.");
  }
  return matches[0];
}

async function requestJson<T>(url: string, schema: z.ZodType<T>, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    credentials: "same-origin",
    cache: "no-store",
    ...init
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = z.object({ error: z.string().optional(), message: z.string().optional() })
      .passthrough()
      .safeParse(body);
    throw new ApiError(
      response.status,
      error.success ? error.data.error ?? "request_failed" : "request_failed",
      error.success ? error.data.message ?? error.data.error ?? `HTTP ${response.status}` : `HTTP ${response.status}`
    );
  }
  const parsed = schema.safeParse(body);
  if (!parsed.success) throw new ApiError(502, "invalid_response", "The server returned an invalid response.");
  return parsed.data;
}

async function mutationJson<T>(url: string, schema: z.ZodType<T>, body: unknown): Promise<T> {
  return requestJson(url, schema, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-topomare-csrf": csrfToken()
    },
    body: JSON.stringify(body)
  });
}

export const ingestApi = {
  session: () => requestJson("/api/v1/auth/session", SessionSchema),
  submissionAuthorization: () => requestJson(
    "/api/v1/integrations/climbing-ingest/submission-authorization",
    SubmissionAuthorizationSchema
  ),
  proposals: (input: { status: string; query: string; limit: number; offset: number }) => {
    const query = new URLSearchParams({
      status: input.status,
      limit: String(input.limit),
      offset: String(input.offset)
    });
    if (input.query.trim()) query.set("q", input.query.trim());
    return requestJson(`/api/review/catalog-proposals?${query}`, ReviewProposalPageSchema);
  },
  finalize: (proposalId: string, body: {
    action: "approve" | "refuse";
    refusalAction?: "abort" | "send_back_to_campaign";
    refusalPrompt?: string;
  }) => mutationJson(
    `/api/review/catalog-proposals/${encodeURIComponent(proposalId)}/finalize`,
    z.object({ proposalId: UuidSchema }).passthrough(),
    body
  ),
  submit: (proposalId: string, selection: {
    visibility: Visibility;
    targetCatalogEntityId?: string;
    baseCatalogVersion?: number;
    parentCatalogEntityId?: string;
    boulderCatalogEntityId?: string;
  }) => mutationJson(
    `/api/review/catalog-proposals/${encodeURIComponent(proposalId)}/submit`,
    CatalogSubmissionSchema,
    { selection }
  ),
  catalogSearch: (input: {
    query: string;
    entityKind?: "PLACE" | "PROBLEM";
    placeKind?: "REGION" | "AREA" | "CRAG" | "SECTOR" | "BOULDER";
  }) => {
    const query = new URLSearchParams({
      q: input.query.trim(),
      sort: "RELEVANCE",
      direction: "DESC",
      limit: "20",
      offset: "0"
    });
    if (input.entityKind) query.set("entityKind", input.entityKind);
    if (input.placeKind) query.set("placeKind", input.placeKind);
    return requestJson(`/api/v1/catalog/search?${query}`, CatalogSearchPageSchema);
  },
  logout: async () => {
    const response = await fetch("/api/v1/auth/logout", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "x-topomare-csrf": csrfToken() }
    });
    if (!response.ok && response.status !== 204) {
      throw new ApiError(response.status, "logout_failed", `Logout failed with HTTP ${response.status}.`);
    }
  }
};

export function beginLogin(): void {
  const returnTo = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  window.location.assign(`/api/v1/auth/login?returnTo=${encodeURIComponent(returnTo)}`);
}
