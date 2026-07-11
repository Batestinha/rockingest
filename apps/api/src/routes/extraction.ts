import { StructuredExtractionRequestSchema } from "@climbing-guide/core";
import type { FastifyInstance } from "fastify";
import { createStructuredExtractor } from "../extraction/providers.js";

export async function registerExtractionRoutes(app: FastifyInstance): Promise<void> {
  app.post("/api/extraction/preview", async (request) => {
    const body = StructuredExtractionRequestSchema.parse(request.body);
    const extractor = createStructuredExtractor();
    const result = await extractor.extract(body);
    return result;
  });
}

