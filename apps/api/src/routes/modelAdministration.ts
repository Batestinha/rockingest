import type { FastifyInstance, FastifyReply } from "fastify";
import { z } from "zod";
import { ModelBudgetStore } from "../modelBudgetStore.js";
import {
  MODEL_CREDENTIAL_COMMISSIONER,
  ModelCredentialService,
  ModelCredentialServiceError
} from "../modelCredentialService.js";
import { hasInternalBearer } from "../internalAuthorization.js";
import {
  requireBrowserMutationCsrf,
  TopomareBrowserError,
  type TopomareBrowserUpstream
} from "../topomareBrowser.js";

const RotateBodySchema = z.object({
  apiKey: z.string().min(20).max(512).refine((value) => value.trim() === value && !/\s/u.test(value))
}).strict();

function errorResponse(error: unknown, reply: FastifyReply): FastifyReply {
  if (error instanceof z.ZodError) {
    return reply.code(400).send({
      error: "invalid_model_credential_request",
      message: "The credential request is invalid.",
      issues: error.issues.map((issue) => ({ path: issue.path, code: issue.code }))
    });
  }
  if (error instanceof TopomareBrowserError) {
    const status = [400, 401, 403].includes(error.statusCode) ? error.statusCode : 502;
    return reply.code(status).send({ error: error.code, message: error.message });
  }
  if (error instanceof ModelCredentialServiceError) {
    return reply.code(error.statusCode).send({ error: error.code, message: error.message });
  }
  throw error;
}

export async function registerModelAdministrationRoutes(
  app: FastifyInstance,
  input: {
    platform: TopomareBrowserUpstream;
    credentials: ModelCredentialService;
    budget: ModelBudgetStore;
  }
): Promise<void> {
  app.get("/api/admin/model-credentials/openai", async (request, reply) => {
    reply.header("cache-control", "no-store");
    try {
      const context = input.platform.context(request.headers);
      await input.platform.requireConfigurationAuthorization(context);
      return await input.credentials.state();
    } catch (error) {
      return errorResponse(error, reply);
    }
  });

  app.put("/api/admin/model-credentials/openai", {
    bodyLimit: 2_048,
    handler: async (request, reply) => {
      reply.header("cache-control", "no-store");
      try {
        const context = input.platform.context(request.headers);
        requireBrowserMutationCsrf(context);
        const authorization = await input.platform.requireConfigurationAuthorization(context);
        const body = RotateBodySchema.parse(request.body);
        return await input.credentials.rotate({
          kind: "human_browser",
          userId: authorization.topomareUserId
        }, body.apiKey);
      } catch (error) {
        return errorResponse(error, reply);
      }
    }
  });

  app.post("/api/admin/model-credentials/openai/revoke", {
    bodyLimit: 128,
    handler: async (request, reply) => {
      reply.header("cache-control", "no-store");
      try {
        const context = input.platform.context(request.headers);
        requireBrowserMutationCsrf(context);
        const authorization = await input.platform.requireConfigurationAuthorization(context);
        const body = z.object({}).strict().parse(request.body ?? {});
        void body;
        return await input.credentials.revoke(authorization.topomareUserId);
      } catch (error) {
        return errorResponse(error, reply);
      }
    }
  });

  app.get("/api/admin/model-budget", async (request, reply) => {
    reply.header("cache-control", "no-store");
    try {
      const context = input.platform.context(request.headers);
      await input.platform.requireConfigurationAuthorization(context);
      return await input.budget.summary();
    } catch (error) {
      return errorResponse(error, reply);
    }
  });
}

export async function registerModelCredentialCommissioningRoute(
  app: FastifyInstance,
  input: {
    credentials: ModelCredentialService;
    internalMutationToken?: string;
  }
): Promise<void> {
  app.put("/api/internal/model-credentials/openai", {
    bodyLimit: 2_048,
    handler: async (request, reply) => {
      reply.header("cache-control", "no-store");
      if (!input.internalMutationToken) {
        return reply.code(503).send({ error: "internal_mutation_disabled" });
      }
      if (!hasInternalBearer(request, input.internalMutationToken)) {
        return reply.code(401).send({ error: "internal_authorization_failed" });
      }
      try {
        const body = RotateBodySchema.parse(request.body);
        return await input.credentials.rotate({
          kind: "machine",
          principal: MODEL_CREDENTIAL_COMMISSIONER
        }, body.apiKey);
      } catch (error) {
        return errorResponse(error, reply);
      }
    }
  });
}
