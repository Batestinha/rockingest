import { describe, expect, it } from "vitest";
import { parseWorkspaceLocation, workspaceHref, nextSourceStage } from "./workflowNavigation.js";

const sourceId = "11111111-1111-4111-8111-111111111111";
const itemId = "22222222-2222-4222-8222-222222222222";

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
