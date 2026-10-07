import type { FastifyInstance } from "fastify";
import {
  applyCodexAcceptanceCriteriaImport,
  exportCodexAcceptanceCriteriaContexts
} from "../codexAcceptanceCriteria.js";
import {
  exportCodexCandidateReviewContexts,
  listCodexCandidateDecisionProposals,
  stageCodexCandidateDecisionImport
} from "../codexCandidateDecisions.js";
import { pool } from "../db.js";

export async function registerCodexDecisionRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/codex/candidate-review-contexts", async (request) => {
    return exportCodexCandidateReviewContexts(pool, request.query);
  });

  app.post("/api/codex/candidate-decisions/import", async (request) => {
    return stageCodexCandidateDecisionImport(pool, request.body);
  });

  app.get("/api/codex/candidate-decision-proposals", async (request) => {
    return listCodexCandidateDecisionProposals(pool, request.query);
  });

  app.get("/api/codex/acceptance-criteria-contexts", async (request) => {
    return exportCodexAcceptanceCriteriaContexts(pool, request.query);
  });

  app.post("/api/codex/acceptance-criteria/import", async (request) => {
    return applyCodexAcceptanceCriteriaImport(pool, request.body);
  });
}
