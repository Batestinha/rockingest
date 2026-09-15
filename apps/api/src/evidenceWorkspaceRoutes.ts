import type { WorkspacePermission } from "./workspaceAuthorization.js";

/** The public facade owns session, CSRF and audit enforcement for these internal handlers. */
export const EVIDENCE_WORKSPACE_ROUTES: ReadonlyArray<{
  method: "GET" | "POST"; path: string; internalPath: string; permission: WorkspacePermission;
  resourceType: string; auditAction?: string; responseIdPath?: readonly string[];
}> = [
  { method: "GET", path: "/reconciliation/clusters", internalPath: "/api/internal/reconciliation/clusters", permission: "review", resourceType: "reconciliation" },
  { method: "GET", path: "/reconciliation/clusters/:id", internalPath: "/api/internal/reconciliation/clusters/:id", permission: "review", resourceType: "reconciliation" },
  { method: "POST", path: "/reconciliation/clusters", internalPath: "/api/internal/reconciliation/clusters", permission: "review", resourceType: "reconciliation", auditAction: "reconciliation.create", responseIdPath: ["subjectId"] },
  { method: "POST", path: "/reconciliation/merge", internalPath: "/api/internal/reconciliation/merge", permission: "review", resourceType: "reconciliation", auditAction: "reconciliation.merge", responseIdPath: ["cluster", "subjectId"] },
  ...["split", "refresh", "override"].map((action) => ({ method: "POST" as const, path: `/reconciliation/clusters/:id/${action}`, internalPath: `/api/internal/reconciliation/clusters/:id/${action}`,
    permission: "review" as const, resourceType: "reconciliation", auditAction: `reconciliation.${action}` })),
  { method: "POST", path: "/reconciliation/candidates/:id/identity", internalPath: "/api/internal/reconciliation/candidates/:id/identity", permission: "review", resourceType: "candidate", auditAction: "candidate.identity" },
  { method: "GET", path: "/reconciliation/candidates/:id/identity", internalPath: "/api/internal/reconciliation/candidates/:id/identity", permission: "review", resourceType: "candidate" },
  { method: "POST", path: "/reconciliation/match", internalPath: "/api/internal/reconciliation/match", permission: "operate", resourceType: "reconciliation", auditAction: "reconciliation.match" },
  { method: "GET", path: "/reconciliation/matches", internalPath: "/api/internal/reconciliation/matches", permission: "review", resourceType: "reconciliation_match" },
  { method: "GET", path: "/reconciliation/matches/:id", internalPath: "/api/internal/reconciliation/matches/:id", permission: "review", resourceType: "reconciliation_match" },
  { method: "GET", path: "/reconciliation/runs", internalPath: "/api/internal/reconciliation/runs", permission: "review", resourceType: "reconciliation_run" },
  { method: "POST", path: "/reconciliation/matches/:id/review", internalPath: "/api/internal/reconciliation/matches/:id/review", permission: "review", resourceType: "reconciliation_match", auditAction: "reconciliation.match.review" },
  { method: "POST", path: "/reconciliation/backfill", internalPath: "/api/internal/reconciliation/backfill", permission: "operate", resourceType: "reconciliation", auditAction: "reconciliation.backfill" },
  { method: "GET", path: "/source-works", internalPath: "/api/internal/source-works", permission: "review", resourceType: "source_work" },
  { method: "POST", path: "/source-works", internalPath: "/api/internal/source-works", permission: "review", resourceType: "source_work", auditAction: "source_work.create", responseIdPath: ["id"] },
  { method: "GET", path: "/source-works/documents", internalPath: "/api/internal/source-works/documents", permission: "review", resourceType: "source_document" },
  { method: "GET", path: "/source-works/documents/:id", internalPath: "/api/internal/source-works/documents/:id", permission: "review", resourceType: "source_document" },
  { method: "POST", path: "/source-works/documents/:id/editions", internalPath: "/api/internal/source-works/documents/:id/editions", permission: "review", resourceType: "source_document", auditAction: "source_edition.confirm" },
  { method: "POST", path: "/source-works/documents/:id/citations", internalPath: "/api/internal/source-works/documents/:id/citations", permission: "review", resourceType: "source_document", auditAction: "source_citation.record" },
  { method: "POST", path: "/source-works/documents/:id/bibliography", internalPath: "/api/internal/source-works/documents/:id/bibliography", permission: "review", resourceType: "source_document", auditAction: "source_bibliography.record" },
  { method: "POST", path: "/source-works/documents/:id/extract-bibliography", internalPath: "/api/internal/source-works/documents/:id/extract-bibliography", permission: "operate", resourceType: "source_document", auditAction: "source_bibliography.extract" },
  { method: "GET", path: "/priority-policies", internalPath: "/api/internal/priority-policies", permission: "configure", resourceType: "source_priority_policy" },
  { method: "POST", path: "/priority-policies", internalPath: "/api/internal/priority-policies", permission: "configure", resourceType: "source_priority_policy", auditAction: "source_priority_policy.version", responseIdPath: ["policyId"] },
  { method: "GET", path: "/evidence/subjects", internalPath: "/api/internal/evidence/subjects", permission: "review", resourceType: "review_subject" },
  { method: "POST", path: "/evidence/subjects", internalPath: "/api/internal/evidence/subjects", permission: "review", resourceType: "review_subject", auditAction: "evidence.subject.create", responseIdPath: ["subjectId"] },
  { method: "GET", path: "/evidence/subjects/:id", internalPath: "/api/internal/evidence/subjects/:id", permission: "review", resourceType: "review_subject" },
  { method: "GET", path: "/evidence/subjects/:id/history", internalPath: "/api/internal/evidence/subjects/:id/history", permission: "review", resourceType: "review_subject" },
  { method: "GET", path: "/evidence/subjects/:id/revisions/:revision", internalPath: "/api/internal/evidence/subjects/:id/revisions/:revision", permission: "review", resourceType: "review_subject" },
  { method: "POST", path: "/evidence/subjects/:id/revisions", internalPath: "/api/internal/evidence/subjects/:id/revisions", permission: "review", resourceType: "review_subject", auditAction: "evidence.subject.revise" },
  { method: "POST", path: "/evidence/subjects/:id/stamps", internalPath: "/api/internal/evidence/subjects/:id/stamps", permission: "review", resourceType: "review_subject", auditAction: "evidence.subject.stamp" },
  { method: "GET", path: "/evidence/artifacts", internalPath: "/api/internal/evidence/artifacts", permission: "review", resourceType: "extraction_artifact" },
  { method: "GET", path: "/evidence/artifacts/:id", internalPath: "/api/internal/evidence/artifacts/:id", permission: "review", resourceType: "extraction_artifact" },
  { method: "POST", path: "/evidence/artifacts/:id/import", internalPath: "/api/internal/evidence/artifacts/:id/import", permission: "operate", resourceType: "extraction_artifact", auditAction: "evidence.artifact.import" },
  { method: "GET", path: "/evidence/items", internalPath: "/api/internal/evidence/items", permission: "review", resourceType: "place_evidence" },
  { method: "POST", path: "/evidence/items/:id/coordinate-interpretation", internalPath: "/api/internal/evidence/items/:id/coordinate-interpretation", permission: "review", resourceType: "place_evidence", auditAction: "evidence.coordinate.interpret", responseIdPath: ["subjectId"] },
  { method: "POST", path: "/evidence/items/:id/dismiss", internalPath: "/api/internal/evidence/items/:id/dismiss", permission: "review", resourceType: "place_evidence", auditAction: "evidence.item.reject", responseIdPath: ["subjectId"] },
  { method: "POST", path: "/evidence/subjects/:id/geographic-features", internalPath: "/api/internal/evidence/subjects/:id/geographic-features", permission: "review", resourceType: "review_subject", auditAction: "evidence.geographic_features.select" },
  { method: "POST", path: "/evidence/subjects/:id/georeference-jobs", internalPath: "/api/internal/evidence/subjects/:id/georeference-jobs", permission: "review", resourceType: "review_subject", auditAction: "evidence.georeference.request" },
  { method: "GET", path: "/evidence/subjects/:id/georeference-jobs", internalPath: "/api/internal/evidence/subjects/:id/georeference-jobs", permission: "review", resourceType: "review_subject" },
  { method: "POST", path: "/evidence/subjects/:id/georeference-jobs/:jobId/import", internalPath: "/api/internal/evidence/subjects/:id/georeference-jobs/:jobId/import", permission: "review", resourceType: "review_subject", auditAction: "evidence.georeference.import" }
];
