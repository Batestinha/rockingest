import type { FastifyInstance } from "fastify";
import {
  applyCodexAcceptanceCriteriaImport,
  exportCodexAcceptanceCriteriaContexts
} from "../codexAcceptanceCriteria.js";
import {
  applyCodexCandidateDecisionImport,
  exportCodexCandidateReviewContexts,
  finalizeCodexCandidateDecisionProposal,
  listCodexCandidateDecisionProposals
} from "../codexCandidateDecisions.js";
import { pool } from "../db.js";
import { z } from "zod";

const ProposalParamsSchema = z.object({ id: z.string().uuid() });

export async function registerCodexDecisionRoutes(app: FastifyInstance): Promise<void> {
  app.get("/api/codex/candidate-review-contexts", async (request) => {
    return exportCodexCandidateReviewContexts(pool, request.query);
  });

  app.post("/api/codex/candidate-decisions/import", async (request) => {
    return applyCodexCandidateDecisionImport(pool, request.body);
  });

  app.get("/api/codex/candidate-decision-proposals", async (request) => {
    return listCodexCandidateDecisionProposals(pool, request.query);
  });

  app.post("/api/codex/candidate-decision-proposals/:id/finalize", async (request) => {
    const params = ProposalParamsSchema.parse(request.params);
    return finalizeCodexCandidateDecisionProposal(pool, params.id, request.body);
  });

  app.get("/api/codex/acceptance-criteria-contexts", async (request) => {
    return exportCodexAcceptanceCriteriaContexts(pool, request.query);
  });

  app.post("/api/codex/acceptance-criteria/import", async (request) => {
    return applyCodexAcceptanceCriteriaImport(pool, request.body);
  });
}
