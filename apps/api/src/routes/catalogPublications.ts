import type { FastifyInstance } from "fastify";
import { z } from "zod";
import {
  CatalogPublicationError,
  type CatalogPublicationService
} from "../catalogPublication.js";
import {
  finalizeCodexCandidateDecisionProposal,
  listCodexCandidateDecisionProposals
} from "../codexCandidateDecisions.js";
import { config } from "../config.js";
import { pool } from "../db.js";
import { sendSourcePageImage } from "./documents.js";
import { workspaceActorForRequest } from "../workspaceFacade.js";
import {
  requireBrowserMutationCsrf,
  requireTopomareIdentityMatch,
  TopomareBrowserError,
  type TopomareBrowserUpstream
} from "../topomareBrowser.js";

const ParamsSchema = z.object({ id: z.string().uuid() }).strict();
const FinalizeBodySchema = z.object({
  action: z.enum(["approve", "refuse"]),
  refusalAction: z.enum(["abort", "send_back_to_campaign"]).optional(),
  refusalPrompt: z.string().trim().max(4_000).optional()
}).strict().superRefine((value, context) => {
  if (value.action === "refuse" && !value.refusalAction) {
    context.addIssue({
      code: z.ZodIssueCode.custom,
      path: ["refusalAction"],
      message: "refusalAction is required when refusing a proposal"
    });
  }
});

function browserErrorStatus(error: TopomareBrowserError): number {
  return error.statusCode === 401 || error.statusCode === 403 || error.statusCode === 400
    ? error.statusCode
    : 502;
}

export async function registerCatalogPublicationRoutes(
  app: FastifyInstance,
  service: CatalogPublicationService,
  upstream: TopomareBrowserUpstream
): Promise<void> {
  app.get("/api/review/catalog-proposals", async (request, reply) => {
    reply.header("cache-control", "no-store");
    try {
      const context = upstream.context(request.headers);
      const session = await upstream.requireSession(context);
      const projection = await upstream.requireReviewAuthorization(context);
      requireTopomareIdentityMatch(session, projection);
      return await listCodexCandidateDecisionProposals(pool, request.query);
    } catch (error) {
      if (error instanceof z.ZodError) {
        return reply.code(400).send({ error: "invalid_review_query", issues: error.issues });
      }
      if (error instanceof TopomareBrowserError) {
        return reply.code(browserErrorStatus(error)).send({ error: error.code, message: error.message });
      }
      throw error;
    }
  });

  app.get("/api/review/source-pages/:id/image", async (request, reply) => {
    reply.header("cache-control", "no-store");
    try {
      const params = ParamsSchema.parse(request.params);
      const context = upstream.context(request.headers);
      const session = await upstream.requireSession(context);
      const projection = await upstream.requireReviewAuthorization(context);
      requireTopomareIdentityMatch(session, projection);
      return await sendSourcePageImage(pool, config.STORAGE_DIR, params.id, reply);
    } catch (error) {
      if (error instanceof z.ZodError) {
        return reply.code(400).send({ error: "invalid_source_page_id", issues: error.issues });
      }
      if (error instanceof TopomareBrowserError) {
        return reply.code(browserErrorStatus(error)).send({ error: error.code, message: error.message });
      }
      throw error;
    }
  });

  app.post("/api/review/catalog-proposals/:id/finalize", async (request, reply) => {
    reply.header("cache-control", "no-store");
    try {
      const params = ParamsSchema.parse(request.params);
      const body = FinalizeBodySchema.parse(request.body);
      const context = upstream.context(request.headers);
      requireBrowserMutationCsrf(context);
      const session = await upstream.requireSession(context);
      const projection = await upstream.requireReviewAuthorization(context);
      requireTopomareIdentityMatch(session, projection);
      const facadeActor = workspaceActorForRequest(request);
      if (facadeActor && facadeActor.topomareUserId !== session.user.id) {
        throw new TopomareBrowserError(
          "identity_projection_mismatch",
          "Platform returned inconsistent Rockingest review identities during one request.",
          502
        );
      }
      return await finalizeCodexCandidateDecisionProposal(pool, params.id, {
        ...body,
        reviewerName: session.user.displayName,
        // Reviewers created through the browser boundary deliberately use the
        // opaque Central UUID as their local primary key. The immutable
        // finalReviewerId already sealed into Catalog evidence is therefore
        // attributable to the authenticated account, never to a mutable name.
        topomareUserId: session.user.id
      });
    } catch (error) {
      if (error instanceof z.ZodError) {
        return reply.code(400).send({ error: "invalid_final_stamp", issues: error.issues });
      }
      if (error instanceof TopomareBrowserError) {
        return reply.code(browserErrorStatus(error)).send({ error: error.code, message: error.message });
      }
      return reply.code(409).send({
        error: "final_stamp_conflict",
        message: "The final stamp could not be applied to the current proposal state."
      });
    }
  });

  app.post("/api/review/catalog-proposals/:id/submit", async (request, reply) => {
    reply.header("cache-control", "no-store");
    const params = ParamsSchema.safeParse(request.params);
    if (!params.success) {
      return reply.code(400).send({ error: "invalid_proposal_id", issues: params.error.issues });
    }

    try {
      const context = upstream.context(request.headers);
      const result = await service.submit(
        params.data.id,
        request.body,
        context,
        workspaceActorForRequest(request)?.topomareUserId
      );
      return reply.code(result.replayed ? 200 : 201).send(result);
    } catch (error) {
      if (error instanceof z.ZodError) {
        return reply.code(400).send({ error: "invalid_catalog_publication", issues: error.issues });
      }
      if (error instanceof TopomareBrowserError) {
        return reply.code(browserErrorStatus(error)).send({ error: error.code, message: error.message });
      }
      if (error instanceof CatalogPublicationError) {
        const statusCode = error.code === "authentication_required"
          ? 401
          : error.code === "permission_denied"
          ? 403
          : error.code === "not_found"
          ? 404
          : error.code === "not_finalized" || error.code === "invalid_mapping" || error.code === "unsupported_entity_type"
          ? 409
          : error.code === "central_rejected" || error.code === "central_response_invalid"
          ? 502
          : 409;
        return reply.code(statusCode).send({ error: error.code, message: error.message });
      }
      throw error;
    }
  });
}
