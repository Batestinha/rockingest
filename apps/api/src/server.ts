import cors from "@fastify/cors";
import multipart from "@fastify/multipart";
import Fastify from "fastify";
import { config } from "./config.js";
import { closeDb } from "./db.js";
import { registerAutoPatchRoutes } from "./routes/autoPatchRuns.js";
import { registerCandidateRoutes } from "./routes/candidates.js";
import { registerDocumentRoutes } from "./routes/documents.js";
import { registerExtractionRoutes } from "./routes/extraction.js";
import { registerLlmUsageRoutes } from "./routes/llmUsage.js";
import { registerParserGapRoutes } from "./routes/parserGaps.js";
import { registerRuntimeReviewRoutes } from "./routes/runtimeReviews.js";
import { registerRuntimeSettingsRoutes } from "./routes/runtimeSettings.js";
import { registerTailscaleRoutes } from "./routes/tailscale.js";
import { registerTrainingCampaignRoutes } from "./routes/trainingCampaigns.js";

const app = Fastify({
  logger: true
});

await app.register(cors, {
  origin: true
});
await app.register(multipart, {
  limits: {
    fileSize: 250 * 1024 * 1024
  }
});

app.get("/health", async () => ({ ok: true }));

await registerDocumentRoutes(app);
await registerCandidateRoutes(app);
await registerExtractionRoutes(app);
await registerRuntimeReviewRoutes(app);
await registerParserGapRoutes(app);
await registerAutoPatchRoutes(app);
await registerRuntimeSettingsRoutes(app);
await registerLlmUsageRoutes(app);
await registerTailscaleRoutes(app);
await registerTrainingCampaignRoutes(app);

const shutdown = async () => {
  await app.close();
  await closeDb();
};

process.on("SIGINT", () => {
  shutdown().finally(() => process.exit(0));
});
process.on("SIGTERM", () => {
  shutdown().finally(() => process.exit(0));
});

await app.listen({
  host: config.API_HOST,
  port: config.API_PORT
});
