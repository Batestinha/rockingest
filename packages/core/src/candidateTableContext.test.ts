import assert from "node:assert/strict";
import test from "node:test";
import { CandidatePayloadSchema, CandidateTableContextSchema } from "./schemas.js";

const tableContext = {
  subsector: "North wall", style: "Deep water solo", type: "Traverse",
  gradeVariants: [
    { columnIndex: 1, header: "Grade wet", rawValue: "6b+", grade: "6b+" },
    { columnIndex: 2, header: "Grade dry", rawValue: "7a", grade: "7a" },
    { columnIndex: 3, header: "Other condition", rawValue: "=" },
    { columnIndex: 4, header: "Unrecorded condition", rawValue: "" }
  ]
};

test("route and boulder review preserves exact conditional cells without selecting a scalar grade", () => {
  for (const entityType of ["sport_route", "boulder_problem", "multipitch_route"] as const) {
    const parsed = CandidatePayloadSchema.parse({ entityType, name: { value: "North Face" }, tableContext });
    assert.ok(parsed.entityType === "sport_route" || parsed.entityType === "boulder_problem" || parsed.entityType === "multipitch_route");
    assert.deepEqual(parsed.tableContext, tableContext);
    assert.equal("grade" in parsed, false);
    assert.equal("equivalentToColumnIndex" in parsed.tableContext!.gradeVariants![2]!, false);
    assert.deepEqual(CandidatePayloadSchema.parse(JSON.parse(JSON.stringify(parsed))), parsed);
  }
  const explicitEquality = { gradeVariants: [{ columnIndex: 255, header: "Explicit legend repeat", rawValue: "=", equivalentToColumnIndex: 0 }] };
  assert.deepEqual(CandidateTableContextSchema.parse(explicitEquality), explicitEquality);
  assert.deepEqual(CandidateTableContextSchema.parse({ subsector: "", style: "", type: "" }), { subsector: "", style: "", type: "" });
  assert.equal("tableContext" in CandidatePayloadSchema.parse({ entityType: "boulder_problem", name: { value: "Legacy record" } }), false);
});

test("conditional table evidence accepts exact bounds and rejects excess or unknown metadata", () => {
  const variant = { columnIndex: 255, header: "h".repeat(500), rawValue: "r".repeat(2000), grade: "g".repeat(50), equivalentToColumnIndex: 0 };
  const bounded = { subsector: "s".repeat(500), style: "s".repeat(500), type: "t".repeat(500), gradeVariants: Array.from({ length: 16 }, (_, columnIndex) => ({ ...variant, columnIndex })) };
  assert.deepEqual(CandidateTableContextSchema.parse(bounded), bounded);
  const invalidVariants = [
    { ...variant, columnIndex: -1 }, { ...variant, columnIndex: 256 }, { ...variant, columnIndex: 0.5 },
    { ...variant, columnIndex: "1" }, { ...variant, header: "" }, { ...variant, header: "h".repeat(501) },
    { ...variant, rawValue: "r".repeat(2001) }, { ...variant, grade: "" }, { ...variant, grade: "g".repeat(51) },
    { ...variant, equivalentToColumnIndex: -1 }, { ...variant, equivalentToColumnIndex: 256 },
    { ...variant, equivalentToColumnIndex: 1.5 }, { ...variant, inferredCanonicalGrade: "6b+" }
  ];
  for (const invalid of invalidVariants) assert.equal(CandidateTableContextSchema.safeParse({ gradeVariants: [invalid] }).success, false);
  for (const key of ["subsector", "style", "type"]) assert.equal(CandidateTableContextSchema.safeParse({ [key]: "x".repeat(501) }).success, false);
  assert.equal(CandidateTableContextSchema.safeParse({ gradeVariants: Array.from({ length: 17 }, () => variant) }).success, false);
  assert.equal(CandidateTableContextSchema.safeParse({ ...tableContext, selectedGrade: "6b+" }).success, false);
  assert.equal(CandidatePayloadSchema.safeParse({ entityType: "sport_route", name: { value: "North Face" }, tableContext: { gradeVariants: invalidVariants } }).success, false);
});

test("route review retains every original route table column", () => {
  const sourceColumns = [
    { columnIndex: 0, header: "Route Name", rawValue: "Via da crista" },
    { columnIndex: 1, header: "Opened by", rawValue: "Paulo Alves, Zé Lino e Manuel Morgado" },
    { columnIndex: 2, header: "Bolt Conditions", rawValue: "No Bolts" }
  ];
  const value = { entityType: "sport_route", gradeSystem: "french_sport", name: { value: "Via da crista" }, tableContext: { sourceColumns } };
  assert.deepEqual(CandidatePayloadSchema.parse(value), value);
  assert.equal(CandidateTableContextSchema.safeParse({ sourceColumns: [{ ...sourceColumns[0], columnIndex: -1 }] }).success, false);
});
