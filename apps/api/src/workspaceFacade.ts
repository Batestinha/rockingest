import type { IncomingMessage } from "node:http";
import type { FastifyInstance, FastifyRequest } from "fastify";
import type { WorkspaceAuditClient } from "./workspaceAudit.js";
import { recordWorkspaceAuditEvent } from "./workspaceAudit.js";
import {
  authorizeWorkspaceRequest,
  type WorkspaceActor,
  type WorkspacePermission,
  type WorkspacePlatformAuthorization
} from "./workspaceAuthorization.js";
import { TopomareBrowserError } from "./topomareBrowser.js";
import { EVIDENCE_WORKSPACE_ROUTES } from "./evidenceWorkspaceRoutes.js";

const WORKSPACE_PREFIX = "/api/workspace/v1";
const UUID_PART = "([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})";
const TIER_PART = "(efficient|balanced|maximum)";

interface WorkspaceRouteRule {
  method: string;
  publicPattern: RegExp;
  internalPath: (match: RegExpExecArray) => string;
  permission: WorkspacePermission;
  mutation?: boolean;
  auditAction?: string;
  resourceType: string;
  resourceId?: (match: RegExpExecArray) => string;
  responseIdPath?: readonly string[];
  identityBoundReview?: boolean;
  uploadLease?: boolean;
}

export interface WorkspaceRouteMatch {
  rule: WorkspaceRouteRule;
  captures: RegExpExecArray;
  publicPath: string;
}

function exact(pathname: string): RegExp {
  return new RegExp(`^${WORKSPACE_PREFIX}${pathname}$`, "u");
}

function route(
  method: string,
  pathname: string,
  internalPath: string | ((match: RegExpExecArray) => string),
  input: Omit<WorkspaceRouteRule, "method" | "publicPattern" | "internalPath">
): WorkspaceRouteRule {
  return {
    method,
    publicPattern: exact(pathname),
    internalPath: typeof internalPath === "string" ? () => internalPath : internalPath,
    ...input
  };
}

const operationRead = { permission: "operate" as const, resourceType: "workspace" };
const reviewRead = { permission: "review" as const, resourceType: "review" };

export const WORKSPACE_ROUTE_RULES: readonly WorkspaceRouteRule[] = [
  route('GET','/sources-overview','/api/internal/sources-overview',{permission:'read',resourceType:'source'}),
  route('GET','/sources-overview/v2','/api/internal/sources-overview/v2',{permission:'read',resourceType:'source'}),
  route('GET',`/sources/${UUID_PART}/facts`,m=>`/api/internal/sources/${m[1]}/facts`,{permission:'read',resourceType:'source',resourceId:m=>m[1]!}),
  route('POST',`/sources/${UUID_PART}/fact-decisions`,m=>`/api/internal/sources/${m[1]}/fact-decisions`,{permission:'review',resourceType:'source',resourceId:m=>m[1]!,mutation:true,auditAction:'source.fact.decisions'}),
  route('PATCH',`/sources/${UUID_PART}/label`,m=>`/api/internal/sources/${m[1]}/label`,{permission:'operate',resourceType:'source',resourceId:m=>m[1]!,mutation:true,auditAction:'source.label'}),
  route('GET','/source-defaults','/api/internal/source-defaults',{permission:'read',resourceType:'source_defaults'}),
  route('GET','/model-settings','/api/internal/model-settings',{permission:'configure',resourceType:'processing_settings'}),
  route('GET','/routing-preview','/api/internal/routing-preview',{permission:'configure',resourceType:'processing_settings'}),
  route('GET','/model-results','/api/internal/model-results',{permission:'configure',resourceType:'processing_settings'}),
  route('PUT','/task-routing','/api/internal/task-routing',{permission:'configure',resourceType:'processing_settings',mutation:true,auditAction:'processing.routing.update'}),
  route('PUT','/source-defaults','/api/internal/source-defaults',{permission:'configure',resourceType:'source_defaults',mutation:true,auditAction:'processing.defaults.update'}),
  route('POST',`/agent-connections/${UUID_PART}/test`,m=>`/api/internal/agent-connections/${m[1]}/test`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.test'}),
  route('GET','/processing-settings','/api/internal/processing-settings',{permission:'configure',resourceType:'processing_settings'}),
  route('PUT','/processing-settings','/api/internal/processing-settings',{permission:'configure',resourceType:'processing_settings',mutation:true,auditAction:'processing.settings.update'}),
  route('POST','/agent-connections','/api/internal/agent-connections',{permission:'configure',resourceType:'agent_connection',mutation:true,auditAction:'agent.connection.create'}),
  route('PATCH',`/agent-connections/${UUID_PART}`,m=>`/api/internal/agent-connections/${m[1]}`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.update'}),
  route('POST',`/agent-connections/${UUID_PART}/disconnect`,m=>`/api/internal/agent-connections/${m[1]}/disconnect`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.disconnect'}),
  route('POST',`/agent-connections/${UUID_PART}/capability-tiers/${TIER_PART}/verify`,m=>`/api/internal/agent-connections/${m[1]}/capability-tiers/${m[2]}/verify`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.tier.verify'}),
  route('GET',`/agent-connections/${UUID_PART}/tests/${UUID_PART}`,m=>`/api/internal/agent-connections/${m[1]}/tests/${m[2]}`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!}),
  route('POST',`/agent-connections/${UUID_PART}/model-catalog/refresh`,m=>`/api/internal/agent-connections/${m[1]}/model-catalog/refresh`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.catalog.refresh'}),
  route('PUT',`/agent-connections/${UUID_PART}/capability-tier-mappings`,m=>`/api/internal/agent-connections/${m[1]}/capability-tier-mappings`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.tier.map'}),
  route('GET',`/agent-connections/${UUID_PART}/login`,m=>`/api/internal/agent-connections/${m[1]}/login`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!}),
  route('POST',`/agent-connections/${UUID_PART}/login`,m=>`/api/internal/agent-connections/${m[1]}/login`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.login'}),
  route('POST',`/agent-connections/${UUID_PART}/login/code`,m=>`/api/internal/agent-connections/${m[1]}/login/code`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.login_code'}),
  route('POST',`/agent-connections/${UUID_PART}/login/${UUID_PART}/cancel`,m=>`/api/internal/agent-connections/${m[1]}/login/${m[2]}/cancel`,{permission:'configure',resourceType:'agent_connection',resourceId:m=>m[1]!,mutation:true,auditAction:'agent.connection.login_cancel'}),
  route('GET','/source-queue','/api/internal/source-queue',{permission:'read',resourceType:'source_queue'}),
  route('GET','/source-queue/v2','/api/internal/source-queue/v2',{permission:'read',resourceType:'source_queue'}),
  route('GET','/source-settings','/api/internal/source-settings',{permission:'configure',resourceType:'codex_readiness'}),
  route('GET',`/sources/${UUID_PART}/detail`,m=>`/api/internal/sources/${m[1]}/detail`,{permission:'read',resourceType:'source',resourceId:m=>m[1]??'unknown'}),
  route('POST',`/sources/${UUID_PART}/control`,m=>`/api/internal/sources/${m[1]}/control`,{permission:'operate',resourceType:'source',resourceId:m=>m[1]??'unknown',mutation:true,auditAction:'source.cycle.control'}),
  route('POST',`/sources/${UUID_PART}/remove`,m=>`/api/internal/sources/${m[1]}/remove`,{permission:'configure',resourceType:'source',resourceId:m=>m[1]??'unknown',mutation:true,auditAction:'source.remove'}),
  route('POST',`/sources/${UUID_PART}/pages/${UUID_PART}/decision`,m=>`/api/internal/sources/${m[1]}/pages/${m[2]}/decision`,{permission:'review',resourceType:'source_page',resourceId:m=>m[2]??'unknown',mutation:true,auditAction:'source.page.decision'}),
  route('POST',`/sources/${UUID_PART}/pages/${UUID_PART}/runtime-review-retry`,m=>`/api/internal/sources/${m[1]}/pages/${m[2]}/runtime-review-retry`,{permission:'operate',resourceType:'source_page',resourceId:m=>m[2]??'unknown',mutation:true,auditAction:'source.runtime.retry'}),
  route('POST',`/sources/${UUID_PART}/groups`,m=>`/api/internal/sources/${m[1]}/groups`,{permission:'operate',resourceType:'source',resourceId:m=>m[1]??'unknown',mutation:true,auditAction:'source.groups.revise'}),
  route('POST',`/sources/${UUID_PART}/batches/${UUID_PART}/retry`,m=>`/api/internal/sources/${m[1]}/batches/${m[2]}/retry`,{permission:'review',resourceType:'submission_batch',resourceId:m=>m[2]??'unknown',mutation:true,auditAction:'source.batch.retry'}),
  route('GET','/automation-control','/api/internal/automation-control',{permission:'operate',resourceType:'automation'}),
  route('POST','/automation-control','/api/internal/automation-control',{permission:'operate',resourceType:'automation',mutation:true,auditAction:'automation.control'}),
  ...EVIDENCE_WORKSPACE_ROUTES.map((entry) => {
    const parameters = [...entry.path.matchAll(/:([A-Za-z]+)/gu)].map((match) => match[1]!);
    const pattern = entry.path.replace(/:([A-Za-z]+)/gu, (_, name: string) => name === "revision" ? "([1-9][0-9]{0,8})" : UUID_PART);
    return route(entry.method, pattern, (match) => {
      let target = entry.internalPath;
      parameters.forEach((name, index) => { target = target.replace(`:${name}`, match[index + 1]!); });
      return target;
    }, {
      permission: entry.permission, resourceType: entry.resourceType,
      ...(entry.auditAction ? { mutation: true, auditAction: entry.auditAction } : {}),
      ...(entry.responseIdPath ? { responseIdPath: entry.responseIdPath } : {}),
      ...(parameters.length ? { resourceId: (match: RegExpExecArray) => match[1] ?? "unknown" } : {})
    });
  }),

  route('POST',`/documents/${UUID_PART}/prepare-source`,m=>`/api/internal/document-workflow/documents/${m[1]}/prepare-source`,{permission:'operate',resourceType:'document',mutation:true,auditAction:'document.prepare_source'}),
  route('GET','/inbox','/api/internal/document-workflow/inbox',{permission:'read',resourceType:'document'}),
  ...(['review-workspace','timeline','source'] as const).map(action=>route('GET',`/documents/${UUID_PART}/${action}`,m=>`/api/internal/document-workflow/documents/${m[1]}/${action}`,{permission:'read',resourceType:'document'})),
  ...(['topo-records','topo-export'] as const).map(action=>route('GET',`/documents/${UUID_PART}/${action}`,m=>`/api/internal/document-workflow/documents/${m[1]}/${action}`,{permission:'read',resourceType:'document'})),
  route('GET',`/documents/${UUID_PART}/topo-export/${UUID_PART}`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-export/${m[2]}`,{permission:'read',resourceType:'document'}),
  route('POST',`/documents/${UUID_PART}/topo-records/rebuild`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-records/rebuild`,{permission:'operate',resourceType:'document',mutation:true,auditAction:'document.topo_records.rebuild'}),
  route('POST',`/documents/${UUID_PART}/topo-records/issues/resolve`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-records/issues/resolve`,{permission:'review',resourceType:'document',mutation:true,auditAction:'document.topo_records.resolve'}),
  route('POST',`/documents/${UUID_PART}/topo-records/images/resolve`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-records/images/resolve`,{permission:'review',resourceType:'document',mutation:true,auditAction:'document.topo_records.image_resolve'}),
  route('POST',`/documents/${UUID_PART}/topo-records/pages/${UUID_PART}/visual-check`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-records/pages/${m[2]}/visual-check`,{permission:'review',resourceType:'source_page',mutation:true,auditAction:'document.topo_records.visual_check'}),
  route('POST',`/documents/${UUID_PART}/topo-records/approve`,m=>`/api/internal/document-workflow/documents/${m[1]}/topo-records/approve`,{permission:'review',resourceType:'document',mutation:true,auditAction:'document.topo_records.approve'}),
  ...(['final-stamp-batches','parser-feedback','mappings'] as const).map(action=>route('POST',`/documents/${UUID_PART}/${action}`,m=>`/api/internal/document-workflow/documents/${m[1]}/${action}`,{permission:'review',resourceType:'document',mutation:true,auditAction:`document.${action.replaceAll('-','_')}`})),
  route('POST',`/documents/${UUID_PART}/issues/${UUID_PART}/resolutions`,m=>`/api/internal/document-workflow/documents/${m[1]}/issues/${m[2]}/resolutions`,{permission:'review',resourceType:'document_issue',mutation:true,auditAction:'document.issue.resolve'}),
  route('POST','/submission-batches','/api/internal/document-workflow/submission-batches',{permission:'submit',resourceType:'submission_batch',mutation:true,auditAction:'submission.batch.create'}),
  route('GET','/submission-batches','/api/internal/document-workflow/submission-batches',{permission:'submit',resourceType:'submission_batch'}),
  route('GET',`/submission-batches/${UUID_PART}`,m=>`/api/internal/document-workflow/submission-batches/${m[1]}`,{permission:'submit',resourceType:'submission_batch'}),
  route('POST',`/submission-batches/${UUID_PART}/retry`,m=>`/api/internal/document-workflow/submission-batches/${m[1]}/retry`,{permission:'submit',resourceType:'submission_batch',mutation:true,auditAction:'submission.batch.retry'}),
  route("POST", "/ingest-batches", "/api/internal/ingest-batches", { ...operationRead, mutation: true, auditAction: "capture.batch.create" }),
  route("GET", "/ingest-batches", "/api/internal/ingest-batches", operationRead),
  route("GET", `/ingest-batches/${UUID_PART}`, m => `/api/internal/ingest-batches/${m[1]}`, operationRead),
  route("GET", `/captures/${UUID_PART}`, m => `/api/internal/captures/${m[1]}`, {permission:"read",resourceType:"capture"}),
  route("POST", `/captures/${UUID_PART}/cleanup-retry`, m => `/api/internal/captures/${m[1]}/cleanup-retry`, { ...operationRead, mutation: true, auditAction: "capture.cleanup.retry" }),
  route("POST", `/captures/${UUID_PART}/cancel`, m => `/api/internal/captures/${m[1]}/cancel`, { ...operationRead, mutation: true, auditAction: "capture.cancel" }),
  route("GET", "/summary", "/api/internal/workspace/summary", operationRead),
  route("GET", "/review/workflow-status", "/api/internal/workspace/workflow-status", reviewRead),
  route("GET", "/evidence/assets", "/api/internal/evidence/assets", { ...reviewRead, resourceType: "source_asset" }),
  route("GET", "/evidence/source-pages", "/api/internal/evidence/source-pages", { ...reviewRead, resourceType: "source_page" }),
  route("POST", `/evidence/source-pages/${UUID_PART}/crops`, (match) => `/api/internal/evidence/source-pages/${match[1]}/crops`, {
    ...reviewRead, mutation: true, auditAction: "evidence.asset.crop", resourceType: "source_page", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/evidence/assets/${UUID_PART}/attest`, (match) => `/api/internal/evidence/assets/${match[1]}/attest`, {
    ...reviewRead, mutation: true, auditAction: "evidence.asset.attest", resourceType: "source_asset", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", "/evidence/catalog-capabilities", "/api/internal/evidence/catalog-capabilities", { ...reviewRead, resourceType: "catalog_capabilities" }),
  route("GET", `/evidence/subjects/${UUID_PART}/catalog-accepted-targets`, (match) => `/api/internal/evidence/subjects/${match[1]}/catalog-accepted-targets`, {
    ...reviewRead, resourceType: "review_subject", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/evidence/subjects/${UUID_PART}/publications`, (match) => `/api/internal/evidence/subjects/${match[1]}/publications`, {
    ...reviewRead, resourceType: "review_subject", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/evidence/subjects/${UUID_PART}/publications/${UUID_PART}`, (match) => `/api/internal/evidence/subjects/${match[1]}/publications/${match[2]}`, {
    ...reviewRead, resourceType: "review_subject", resourceId: (match) => match[1] ?? "unknown"
  }),
  ...(["publication-preview", "publications"] as const).map((action) => route("POST", `/evidence/subjects/${UUID_PART}/${action}`, (match) => `/api/internal/evidence/subjects/${match[1]}/${action}`, {
    permission: "submit", mutation: true, auditAction: action === "publications" ? "evidence.subject.submit" : "evidence.subject.preview",
    resourceType: "review_subject", resourceId: (match) => match[1] ?? "unknown"
  })),
  route("GET", `/evidence/assets/${UUID_PART}/image`, (match) => `/api/internal/evidence/assets/${match[1]}/image`, {
    ...reviewRead, resourceType: "source_asset", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", "/workflow-status", "/api/internal/workspace/workflow-status", operationRead),

  route("GET", "/documents", "/api/documents", { ...operationRead, resourceType: "source_document" }),
  route("POST", "/uploads", "/api/source-uploads", {
    permission: "operate", mutation: true, auditAction: "source.upload.start", resourceType: "source_upload",
    responseIdPath: ["uploadId"], uploadLease: true
  }),
  route("GET", `/uploads/${UUID_PART}`, (match) => `/api/source-uploads/${match[1]}`, {
    ...operationRead, resourceType: "source_upload", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("PUT", `/uploads/${UUID_PART}/chunks/(0|[1-9][0-9]{0,10})`, (match) => `/api/source-uploads/${match[1]}/chunks/${match[2]}`, {
    permission: "operate", mutation: true, auditAction: "source.upload.chunk", resourceType: "source_upload",
    resourceId: (match) => match[1] ?? "unknown", uploadLease: true
  }),
  ...(["complete", "cancel"] as const).map((action) => route("POST", `/uploads/${UUID_PART}/${action}`, (match) => `/api/source-uploads/${match[1]}/${action}`, {
    permission: "operate", mutation: true, auditAction: `source.upload.${action}`, resourceType: "source_upload",
    resourceId: (match) => match[1] ?? "unknown", uploadLease: true
  })),
  route("POST", "/documents", "/api/documents", {
    permission: "operate", mutation: true, auditAction: "source.upload", resourceType: "source_document",
    responseIdPath: ["document", "id"], uploadLease: true
  }),
  route("POST", `/documents/${UUID_PART}/reingest`, (match) => `/api/documents/${match[1]}/reingest`, {
    permission: "operate", mutation: true, auditAction: "source.reingest", resourceType: "source_document",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/documents/${UUID_PART}/pages`, (match) => `/api/documents/${match[1]}/pages`, {
    ...operationRead, resourceType: "source_document", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/source-pages/${UUID_PART}/image`, (match) => `/api/source-pages/${match[1]}/image`, {
    permission: "read", resourceType: "source_page", resourceId: (match) => match[1] ?? "unknown"
  }),

  route("GET", "/web-sources", "/api/web-sources", { ...operationRead, resourceType: "web_source" }),
  route("POST", "/web-sources", "/api/web-sources", {
    permission: "operate", mutation: true, auditAction: "web_source.create", resourceType: "web_source",
    responseIdPath: ["webSource", "id"]
  }),
  route("GET", `/web-sources/${UUID_PART}`, (match) => `/api/web-sources/${match[1]}`, {
    ...operationRead, resourceType: "web_source", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("PATCH", `/web-sources/${UUID_PART}`, (match) => `/api/web-sources/${match[1]}`, {
    permission: "operate", mutation: true, auditAction: "web_source.update", resourceType: "web_source",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/web-sources/${UUID_PART}/checks`, (match) => `/api/web-sources/${match[1]}/checks`, {
    permission: "operate", mutation: true, auditAction: "web_source.check.enqueue", resourceType: "web_source",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/web-sources/${UUID_PART}/checks`, (match) => `/api/web-sources/${match[1]}/checks`, {
    ...operationRead, resourceType: "web_source", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/web-sources/${UUID_PART}/snapshots`, (match) => `/api/web-sources/${match[1]}/snapshots`, {
    ...operationRead, resourceType: "web_source", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/web-sources/${UUID_PART}/changes`, (match) => `/api/web-sources/${match[1]}/changes`, {
    ...reviewRead, resourceType: "web_source", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/web-sources/${UUID_PART}/changes/${UUID_PART}/review`, (match) => (
    `/api/web-sources/${match[1]}/changes/${match[2]}/review`
  ), {
    permission: "review", mutation: true, auditAction: "web_change.review", resourceType: "web_source_change",
    resourceId: (match) => match[2] ?? "unknown", identityBoundReview: true
  }),

  route("GET", "/candidates", "/api/candidates", { ...reviewRead, resourceType: "candidate" }),
  route("GET", `/candidates/${UUID_PART}`, (match) => `/api/candidates/${match[1]}`, {
    ...reviewRead, resourceType: "candidate", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/candidates/${UUID_PART}/review`, (match) => `/api/candidates/${match[1]}/review`, {
    permission: "review", mutation: true, auditAction: "candidate.review", resourceType: "candidate",
    resourceId: (match) => match[1] ?? "unknown", identityBoundReview: true
  }),
  route("POST", `/candidates/${UUID_PART}/repair`, (match) => `/api/candidates/${match[1]}/repair`, {
    permission: "operate", mutation: true, auditAction: "candidate.repair.enqueue", resourceType: "candidate",
    resourceId: (match) => match[1] ?? "unknown"
  }),

  route("GET", "/review/proposals", "/api/review/catalog-proposals", { ...reviewRead, resourceType: "catalog_proposal" }),
  route("POST", `/review/proposals/${UUID_PART}/final-stamp`, (match) => (
    `/api/review/catalog-proposals/${match[1]}/finalize`
  ), {
    permission: "review", mutation: true, auditAction: "proposal.final_stamp", resourceType: "catalog_proposal",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/review/proposals/${UUID_PART}/submit`, (match) => (
    `/api/review/catalog-proposals/${match[1]}/submit`
  ), {
    permission: "submit", mutation: true, auditAction: "proposal.submit", resourceType: "catalog_proposal",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", "/catalog/search", "/api/v1/catalog/search", { permission: "submit", resourceType: "catalog" }),

  route("GET", "/operations/runtime-reviews", "/api/runtime-reviews", { ...operationRead, resourceType: "runtime_review" }),
  route("GET", `/operations/runtime-reviews/${UUID_PART}`, (match) => `/api/runtime-reviews/${match[1]}`, {
    ...operationRead, resourceType: "runtime_review", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/operations/runtime-reviews/${UUID_PART}/findings/${UUID_PART}/accept`, (match) => (
    `/api/runtime-reviews/${match[1]}/findings/${match[2]}/accept`
  ), {
    permission: "operate", mutation: true, auditAction: "runtime_finding.accept", resourceType: "runtime_finding",
    resourceId: (match) => match[2] ?? "unknown"
  }),
  route("POST", `/operations/runtime-reviews/${UUID_PART}/findings/${UUID_PART}/reject`, (match) => (
    `/api/runtime-reviews/${match[1]}/findings/${match[2]}/reject`
  ), {
    permission: "operate", mutation: true, auditAction: "runtime_finding.reject", resourceType: "runtime_finding",
    resourceId: (match) => match[2] ?? "unknown"
  }),
  route("POST", `/operations/deterministic-feedback/${UUID_PART}/status`, (match) => (
    `/api/deterministic-feedback/${match[1]}/status`
  ), {
    permission: "operate", mutation: true, auditAction: "deterministic_feedback.update", resourceType: "deterministic_feedback",
    resourceId: (match) => match[1] ?? "unknown"
  }),

  route("GET", "/operations/parser-gaps", "/api/parser-gaps", { ...operationRead, resourceType: "parser_gap" }),
  route("POST", "/operations/parser-gaps/refresh", "/api/parser-gaps/refresh", {
    permission: "operate", mutation: true, auditAction: "parser_gap.refresh", resourceType: "parser_gap",
    resourceId: () => "all"
  }),
  route("GET", `/operations/parser-gaps/${UUID_PART}`, (match) => `/api/parser-gaps/${match[1]}`, {
    ...operationRead, resourceType: "parser_gap", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/operations/parser-gaps/${UUID_PART}/status`, (match) => `/api/parser-gaps/${match[1]}/status`, {
    permission: "operate", mutation: true, auditAction: "parser_gap.status", resourceType: "parser_gap",
    resourceId: (match) => match[1] ?? "unknown"
  }),
  route("POST", `/operations/parser-gaps/${UUID_PART}/patch-runs`, (match) => `/api/parser-gaps/${match[1]}/patch-runs`, {
    permission: "operate", mutation: true, auditAction: "parser_patch.create", resourceType: "parser_gap",
    resourceId: (match) => match[1] ?? "unknown"
  }),

  route("GET", "/operations/campaigns", "/api/training-campaigns", { ...operationRead, resourceType: "training_campaign" }),
  route("POST", "/operations/campaigns", "/api/training-campaigns", {
    permission: "operate", mutation: true, auditAction: "campaign.create", resourceType: "training_campaign",
    responseIdPath: ["campaign", "id"]
  }),
  ...(["start", "pause", "abort", "autonomy", "run-iteration", "evaluate"] as const).map((action) => (
    route("POST", `/operations/campaigns/${UUID_PART}/${action}`, (match) => `/api/training-campaigns/${match[1]}/${action}`, {
      permission: "operate", mutation: true, auditAction: `campaign.${action.replace("-", "_")}`,
      resourceType: "training_campaign", resourceId: (match) => match[1] ?? "unknown"
    })
  )),
  route("POST", "/operations/campaigns/advance-autonomous", "/api/training-campaigns/advance-autonomous", {
    permission: "operate", mutation: true, auditAction: "campaign.advance_autonomous", resourceType: "training_campaign",
    resourceId: () => "eligible"
  }),
  route("GET", `/operations/campaigns/${UUID_PART}`, (match) => `/api/training-campaigns/${match[1]}`, {
    ...operationRead, resourceType: "training_campaign", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/operations/campaigns/${UUID_PART}/activity`, (match) => `/api/training-campaigns/${match[1]}/activity`, {
    ...operationRead, resourceType: "training_campaign", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", `/operations/campaigns/${UUID_PART}/history`, (match) => `/api/training-campaigns/${match[1]}/history`, {
    ...operationRead, resourceType: "training_campaign", resourceId: (match) => match[1] ?? "unknown"
  }),

  route("GET", "/operations/patch-runs", "/api/auto-patch-runs", { ...operationRead, resourceType: "parser_patch_run" }),
  route("GET", "/operations/patch-runs/metrics", "/api/auto-patch-runs/metrics", { ...operationRead, resourceType: "parser_patch_run" }),
  route("GET", `/operations/patch-runs/${UUID_PART}`, (match) => `/api/auto-patch-runs/${match[1]}`, {
    ...operationRead, resourceType: "parser_patch_run", resourceId: (match) => match[1] ?? "unknown"
  }),
  ...(["rollback", "cancel", "approve-auto-merge"] as const).map((action) => (
    route("POST", `/operations/patch-runs/${UUID_PART}/${action}`, (match) => `/api/auto-patch-runs/${match[1]}/${action}`, {
      permission: "operate", mutation: true, auditAction: `parser_patch.${action.replaceAll("-", "_")}`,
      resourceType: "parser_patch_run", resourceId: (match) => match[1] ?? "unknown"
    })
  )),
  route("GET", "/operations/codex-runtime", "/api/internal/workspace/codex-runtime", { ...operationRead, resourceType: "codex_runtime" }),
  route("GET", "/operations/codex-auth", "/api/internal/workspace/codex-auth", {
    permission: "configure", resourceType: "codex_auth_session"
  }),
  route("POST", "/operations/codex-auth/sessions", "/api/internal/workspace/codex-auth/sessions", {
    permission: "configure", mutation: true, auditAction: "codex.account_login.start",
    resourceType: "codex_auth_session", responseIdPath: ["session", "id"]
  }),
  route("POST", `/operations/codex-auth/sessions/${UUID_PART}/cancel`, (match) => (
    `/api/internal/workspace/codex-auth/sessions/${match[1]}/cancel`
  ), {
    permission: "configure", mutation: true, auditAction: "codex.account_login.cancel",
    resourceType: "codex_auth_session", resourceId: (match) => match[1] ?? "unknown"
  }),
  route("GET", "/operations/audit", "/api/internal/workspace/audit", { ...operationRead, resourceType: "workspace_audit" }),
  route("GET", "/operations/settings", "/api/internal/workspace/settings", { ...operationRead, resourceType: "runtime_setting" }),
  route("PUT", "/operations/settings/([A-Za-z][A-Za-z0-9.]*)", (match) => (
    `/api/internal/workspace/settings/${match[1]}`
  ), {
    permission: "operate", mutation: true, auditAction: "automation.setting", resourceType: "runtime_setting",
    resourceId: (match) => match[1] ?? "unknown"
  })
] as const;

const requestMatches = new WeakMap<object, WorkspaceRouteMatch>();
const requestActors = new WeakMap<object, WorkspaceActor>();

export function workspaceFacadeRewriteUrl(request: Pick<IncomingMessage, "method" | "url">): string {
  const rawUrl = request.url ?? "/";
  const parsed = new URL(rawUrl, "http://workspace.invalid");
  for (const rule of WORKSPACE_ROUTE_RULES) {
    if (request.method !== rule.method) continue;
    const captures = rule.publicPattern.exec(parsed.pathname);
    if (!captures) continue;
    requestMatches.set(request, { rule, captures, publicPath: parsed.pathname });
    return `${rule.internalPath(captures)}${parsed.search}`;
  }
  return rawUrl;
}

export function workspaceActorForRequest(request: FastifyRequest): WorkspaceActor | undefined {
  return requestActors.get(request.raw);
}

export function isWorkspaceFacadeRequest(request: FastifyRequest): boolean {
  return requestMatches.has(request.raw);
}

function forbiddenIdentityField(body: unknown): string | null {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const forbidden = new Set([
    "reviewerName", "reviewerEmail", "topomareUserId", "submittedByUserId", "actorUserId", "operatorUserId"
  ]);
  return Object.keys(body).find((key) => forbidden.has(key)) ?? null;
}

function valueAtPath(value: unknown, path: readonly string[]): unknown {
  let current = value;
  for (const key of path) {
    if (!current || typeof current !== "object" || Array.isArray(current)) return undefined;
    current = (current as Record<string, unknown>)[key];
  }
  return current;
}

function parsedPayload(payload: unknown): unknown {
  try {
    if (typeof payload === "string") return JSON.parse(payload) as unknown;
    if (Buffer.isBuffer(payload)) return JSON.parse(payload.toString("utf8")) as unknown;
  } catch {
    return undefined;
  }
  return undefined;
}

function rewriteWorkspaceUrls(payload: unknown): unknown {
  if (typeof payload !== "string") return payload;
  return payload.replace(/("imageUrl"\s*:\s*")\/api\/(?:review\/)?source-pages\/([0-9a-fA-F-]{36})\/image(")/gu,
    `$1${WORKSPACE_PREFIX}/source-pages/$2/image$3`);
}

interface UploadLeaseClient extends WorkspaceAuditClient {
  release: () => void;
}

interface WorkspaceFacadeDatabase extends WorkspaceAuditClient {
  connect: () => Promise<UploadLeaseClient>;
}

const uploadLeases = new WeakMap<object, UploadLeaseClient>();

async function releaseUploadLease(request: FastifyRequest): Promise<void> {
  const client = uploadLeases.get(request.raw);
  if (!client) return;
  uploadLeases.delete(request.raw);
  try {
    await client.query("SELECT pg_advisory_unlock(hashtextextended($1, 0))", ["workspace-browser-upload"]);
  } finally {
    client.release();
  }
}

export async function registerWorkspaceFacadeHooks(
  app: FastifyInstance,
  dependencies: { platform: WorkspacePlatformAuthorization; database: WorkspaceFacadeDatabase; invalidateEvidenceReadiness?: () => void }
): Promise<void> {
  app.addHook("onRequest", async (request, reply) => {
    const match = requestMatches.get(request.raw);
    if (!match) return;
    reply.header("cache-control", "no-store");
    try {
      const authorization = await authorizeWorkspaceRequest(dependencies.platform, request.headers, {
        permission: match.rule.permission,
        mutation: match.rule.mutation === true
      });
      requestActors.set(request.raw, authorization.actor);
      if (match.rule.uploadLease) {
        const client = await dependencies.database.connect();
        const result = await client.query(
          "SELECT pg_try_advisory_lock(hashtextextended($1, 0)) AS acquired",
          ["workspace-browser-upload"]
        );
        if (result.rows[0]?.acquired !== true) {
          client.release();
          return reply.code(409).send({
            error: "upload_already_active",
            message: "Another browser upload is active. Uploads are processed sequentially."
          });
        }
        uploadLeases.set(request.raw, client);
      }
    } catch (error) {
      if (error instanceof TopomareBrowserError) {
        return reply.code(error.statusCode).send({ error: error.code, message: error.message });
      }
      throw error;
    }
  });

  app.addHook("preValidation", async (request, reply) => {
    const match = requestMatches.get(request.raw);
    if (!match?.rule.mutation) return;
    const forgedField = forbiddenIdentityField(request.body);
    if (forgedField) {
      return reply.code(400).send({
        error: "forged_identity",
        message: `Browser mutation field ${forgedField} is forbidden; identity comes from Platform.`
      });
    }
    if (match.rule.identityBoundReview && request.body && typeof request.body === "object" && !Array.isArray(request.body)) {
      const actor = requestActors.get(request.raw);
      if (!actor) throw new Error("Workspace actor is unavailable after authorization.");
      (request.body as Record<string, unknown>).reviewerName = actor.displayName;
    }
  });

  app.addHook("onSend", async (request, reply, payload) => {
    const match = requestMatches.get(request.raw);
    const actor = requestActors.get(request.raw);
    if (
      match?.rule.auditAction
      && actor
      && reply.statusCode >= 200
      && reply.statusCode < 300
    ) {
      dependencies.invalidateEvidenceReadiness?.();
      const responseBody = parsedPayload(payload);
      const responseId = match.rule.responseIdPath
        ? valueAtPath(responseBody, match.rule.responseIdPath)
        : undefined;
      const resourceId = typeof responseId === "string"
        ? responseId
        : match.rule.resourceId?.(match.captures) ?? "collection";
      await recordWorkspaceAuditEvent(dependencies.database, {
        actor,
        action: match.rule.auditAction,
        resourceType: match.rule.resourceType,
        resourceId,
        details: { statusCode: reply.statusCode }
      });
    }
    // Evidence and sealed envelopes must retain their exact source content.
    if (match?.rule.internalPath(match.captures).startsWith("/api/internal/evidence/")) return payload;
    return rewriteWorkspaceUrls(payload);
  });

  app.addHook("onResponse", releaseUploadLease);
  app.addHook("onError", releaseUploadLease);
}

export const workspaceFacadeInternals = {
  forbiddenIdentityField,
  parsedPayload,
  rewriteWorkspaceUrls,
  requestMatches
};
