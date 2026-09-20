import { describe, expect, it } from "vitest";
import { parseWorkspaceLocation, workspaceHref, nextSourceStage, sourceEvidencePhase } from "./workflowNavigation.js";
import type { SourceWorkflow } from "./api.js";

const sourceId = "11111111-1111-4111-8111-111111111111";
const itemId = "22222222-2222-4222-8222-222222222222";

describe("source evidence progress", () => {
  const phases: SourceWorkflow["phases"] = { capture: "complete", parse: "complete", codex: "complete", humanReview: "complete", submission: "complete" };
  const evidenceReview: NonNullable<SourceWorkflow["evidenceReview"]> = { sourceDocumentId: sourceId, status: "current", totalSubjects: 0, checkedSubjects: 0,
    currentApproved: 0, pending: 0, stale: 0, blocked: 0, unclusteredCandidates: 0, truncated: false, complete: true,
    currentApprovedPublishable: 0, pendingPublication: 0, submitted: 0, publicationComplete: true, pendingEvidenceImports: 0, uninterpretedEvidenceItems: 0 };

  it("does not invent unfinished evidence work for a completed source without separate evidence subjects", () => {
    expect(sourceEvidencePhase({ phases })).toBe("complete");
    expect(sourceEvidencePhase({ phases, evidenceReview })).toBe("complete");
  });
  it("keeps evidence waiting until extraction finishes", () => {
    expect(sourceEvidencePhase({ phases: { ...phases, parse: "queued" }, evidenceReview })).toBe("not_started");
    expect(sourceEvidencePhase({ phases: { ...phases, humanReview: "not_started", submission: "not_started" } })).toBe("not_started");
  });
  it("keeps incomplete or unavailable evidence visible even after candidate decisions", () => {
    for (const review of [{ ...evidenceReview, complete: false, pending: 1 }, { ...evidenceReview, status: "unavailable" as const },
      { ...evidenceReview, status: "truncated" as const, truncated: true }]) {
      expect(sourceEvidencePhase({ phases, evidenceReview: review })).toBe("awaiting_action");
    }
  });
});

describe("source journey navigation", () => {
  it("restores the source, stage and selected proposal from a shared or refreshed URL", () => {
    const location = parseWorkspaceLocation(`?view=source&source=${sourceId}&stage=submit&item=${itemId}`, "dashboard");
    expect(location).toEqual({ view: "source", sourceId, stage: "submit", itemId });
    expect(workspaceHref(location)).toBe(`?view=source&source=${sourceId}&stage=submit&item=${itemId}`);
  });

  it("drops an invalid source or review item before querying the API", () => {
    expect(parseWorkspaceLocation("?view=source&source=invalid&stage=submit", "review")).toEqual({ view: "review" });
    expect(parseWorkspaceLocation(`?view=source&source=${sourceId}&stage=unknown&item=invalid`, "dashboard"))
      .toEqual({ view: "source", sourceId, stage: "intake" });
    expect(parseWorkspaceLocation(`?view=operations&source=${sourceId}&item=${itemId}`, "dashboard"))
      .toEqual({ view: "operations", sourceId });
  });

  it("retains the immutable snapshot and evidence subject when a monitored source changes", () => {
    const location = { view: "source" as const, sourceId, stage: "evidence" as const, subjectId: itemId, documentId: sourceId };
    expect(parseWorkspaceLocation(workspaceHref(location), "dashboard")).toEqual(location);
  });

  it.each([
    ["reingest", "intake"], ["retry_capture", "intake"], ["inspect_codex_runtime", "codex"],
    ["final_stamp", "stamp"], ["review_source_evidence", "evidence"],
    ["reconcile_source_candidates", "reconcile"], ["map_and_submit", "submit"], ["inspect_receipt", "submit"], ["inspect_final_decisions", "submit"]
  ])("routes %s to the source's %s stage", (action, expected) => {
    expect(nextSourceStage(action)).toBe(expected);
  });
});
