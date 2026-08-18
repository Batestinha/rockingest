import type { FastifyInstance } from "fastify";
import { z } from "zod";
import {
  CatalogPublicationError,
  type CatalogPublicationService
} from "../catalogPublication.js";

const ParamsSchema = z.object({ id: z.string().uuid() }).strict();

export async function registerCatalogPublicationRoutes(
  app: FastifyInstance,
  service: CatalogPublicationService | undefined
): Promise<void> {
  app.post("/api/codex/candidate-decision-proposals/:id/catalog-proposal", async (request, reply) => {
    if (!service) {
      return reply.code(503).send({
        error: "catalog_not_configured",
        message: "The central Topomare Catalog API origin is not configured."
      });
    }
    const params = ParamsSchema.safeParse(request.params);
    if (!params.success) {
      return reply.code(400).send({ error: "invalid_proposal_id", issues: params.error.issues });
    }
    const authorization = request.headers.authorization;
    if (!authorization || !/^Bearer [^\s]+$/u.test(authorization)) {
      return reply.code(401).send({ error: "catalog_authentication_required" });
    }

    try {
      const result = await service.submit(params.data.id, request.body, authorization);
      return reply.code(result.replayed ? 200 : 201).send(result);
    } catch (error) {
      if (error instanceof z.ZodError) {
        return reply.code(400).send({ error: "invalid_catalog_publication", issues: error.issues });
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
