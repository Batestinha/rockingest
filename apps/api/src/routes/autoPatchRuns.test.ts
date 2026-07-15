import assert from "node:assert/strict";
import test from "node:test";

process.env.DATABASE_URL ??= "postgres://user:pass@localhost:5432/climbing_guide_test";

const { riskLevelForParserGap } = await import("./autoPatchRuns.js");

test("scores route parser gaps as low risk when severity is not high", () => {
  assert.equal(
    riskLevelForParserGap({
      component: "route_parser",
      gapKey: "finding:route_parser:missing_candidate:sport_route:missed table row",
      summary: "missing_candidate / sport_route: route table line missed",
      severity: "medium"
    }),
    "low"
  );
});

test("scores route table candidate detection as low risk even for high-severity evidence", () => {
  assert.equal(
    riskLevelForParserGap({
      component: "route_parser",
      gapKey: "finding:route_parser:route_table_candidate_detection",
      summary: "Route table rows with labels, names, grades, or project status should produce candidate rows.",
      severity: "high"
    }),
    "low"
  );
});

test("scores safety-sensitive parser gaps as high risk", () => {
  assert.equal(
    riskLevelForParserGap({
      component: "route_parser",
      gapKey: "finding:route_parser:missing_candidate:access_note:restricted access missed",
      summary: "restricted access missed",
      severity: "medium"
    }),
    "high"
  );
});
