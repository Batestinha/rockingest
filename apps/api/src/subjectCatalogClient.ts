import { z } from "zod";
import { CatalogProposalApiClient, type CentralCatalogSubmissionAuthorization, type CentralProposalResponse } from "./catalogPublication.js";
import { CatalogClimbingIngestIntakeV1Schema, CatalogProposalReviewDetailSchema, type CatalogProposalReviewDetail } from "./rockdb-contract/catalog.js";
import { CatalogCapabilitiesV2Schema, CatalogProposalEnvelopeV2Schema, requireCatalogCapabilitiesV2 } from "./rockdb-contract/catalog-v2.js";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { EvidenceReviewError } from "./evidenceReviewStore.js";
import { requireBrowserMutationCsrf, type TopomareBrowserRequestContext, type TopomareBrowserUpstream } from "./topomareBrowser.js";
import type { SubjectPublicationEnvelope } from "./subjectPublicationProjection.js";

export type SubjectCatalogCapabilities = z.infer<typeof CatalogCapabilitiesV2Schema>;
export interface SubjectCatalogTransport {
  authorize(context: TopomareBrowserRequestContext): Promise<CentralCatalogSubmissionAuthorization>;
  capabilities(context: TopomareBrowserRequestContext): Promise<SubjectCatalogCapabilities>;
  requireCapabilities(envelope: SubjectPublicationEnvelope, context: TopomareBrowserRequestContext): Promise<void>;
  submit(envelope: SubjectPublicationEnvelope, context: TopomareBrowserRequestContext): Promise<CentralProposalResponse>;
  reviewProposal(proposalId: string, context: TopomareBrowserRequestContext): Promise<CatalogProposalReviewDetail | null>;
}
const ReceiptSchema = z.object({ id: z.string().uuid(), state: z.enum(["SUBMITTED", "IN_REVIEW", "CHANGES_REQUESTED", "ACCEPTED", "REJECTED", "WITHDRAWN"]),
  payloadSha256: z.string().regex(/^[a-f0-9]{64}$/), created: z.boolean() }).strict();
async function boundedJson(response: Response, maximumBytes = 256 * 1024): Promise<unknown> {
  const reader = response.body?.getReader();
  if (!reader) throw new EvidenceReviewError(502, "catalog_response_invalid", "RockDB returned an empty response");
  let size = 0; const chunks: Uint8Array[] = [];
  try {
    while (true) {
      const chunk = await reader.read(); if (chunk.done) break;
      size += chunk.value.byteLength;
      if (size > maximumBytes) throw new EvidenceReviewError(502, "catalog_response_invalid", "RockDB response exceeded its contract bound");
      chunks.push(chunk.value);
    }
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    if (error instanceof EvidenceReviewError) throw error;
    throw new EvidenceReviewError(502, "catalog_response_invalid", "RockDB returned invalid JSON");
  } finally { reader.releaseLock(); }
}
export class SubjectCatalogClient implements SubjectCatalogTransport {
  private readonly identity: CatalogProposalApiClient;
  constructor(platform: TopomareBrowserUpstream, private readonly rockdb: TopomareBrowserUpstream) {
    this.identity = new CatalogProposalApiClient(platform, rockdb);
  }
  authorize(context: TopomareBrowserRequestContext) { return this.identity.authorizeSubmission(context); }
  async reviewProposal(proposalId: string, context: TopomareBrowserRequestContext): Promise<CatalogProposalReviewDetail | null> {
    const id = z.string().uuid().parse(proposalId);
    const response = await this.rockdb.fetch({ method: "GET", pathAndQuery: `/v2/catalog/review/proposals/${id}`, context });
    if ([401, 403, 404].includes(response.status)) { await response.body?.cancel(); return null; }
    if (!response.ok) throw new EvidenceReviewError(502, "catalog_review_unavailable", "Catalog accepted-target evidence is unavailable");
    const parsed = CatalogProposalReviewDetailSchema.safeParse(await boundedJson(response, 2 * 1024 * 1024));
    if (!parsed.success || parsed.data.proposal.id !== id) throw new EvidenceReviewError(502, "catalog_review_invalid", "RockDB returned incompatible proposal review evidence");
    return parsed.data;
  }
  async capabilities(context: TopomareBrowserRequestContext): Promise<SubjectCatalogCapabilities> {
    const response = await this.rockdb.fetch({ method: "GET", pathAndQuery: "/v2/catalog/capabilities", context });
    if (!response.ok) throw new EvidenceReviewError(503, "catalog_capabilities_unavailable", "RockDB V2 capabilities are unavailable");
    const parsed = CatalogCapabilitiesV2Schema.safeParse(await boundedJson(response));
    if (!parsed.success) throw new EvidenceReviewError(503, "catalog_capabilities_invalid", "RockDB returned incompatible Catalog V2 capabilities");
    return parsed.data;
  }
  async requireCapabilities(envelope: SubjectPublicationEnvelope, context: TopomareBrowserRequestContext): Promise<void> {
    if (envelope.schemaVersion === 1) return;
    try { requireCatalogCapabilitiesV2(envelope, await this.capabilities(context)); }
    catch (error) {
      if (error instanceof EvidenceReviewError) throw error;
      throw new EvidenceReviewError(409, "catalog_family_unavailable", "The selected Catalog V2 family is not commissioned; this publication stays pending");
    }
  }
  async submit(input: SubjectPublicationEnvelope, context: TopomareBrowserRequestContext): Promise<CentralProposalResponse> {
    requireBrowserMutationCsrf(context);
    const envelope = input.schemaVersion === 1 ? CatalogClimbingIngestIntakeV1Schema.parse(input) : CatalogProposalEnvelopeV2Schema.parse(input);
    await this.requireCapabilities(envelope, context);
    const response = await this.rockdb.fetch({ method: "POST", pathAndQuery: envelope.schemaVersion === 1 ? "/v1/catalog/proposals" : "/v2/catalog/proposals",
      context, body: canonicalJson(envelope), contentType: "application/json" });
    const body = await boundedJson(response);
    if (!response.ok) throw new EvidenceReviewError(response.status === 401 || response.status === 403 || response.status === 409 ? response.status : 502,
      "catalog_submission_rejected", `RockDB rejected this exact sealed proposal (HTTP ${response.status})`);
    const parsed = ReceiptSchema.safeParse(body);
    if (!parsed.success) throw new EvidenceReviewError(502, "catalog_receipt_invalid", "RockDB returned an incompatible submission receipt");
    return parsed.data;
  }
}
