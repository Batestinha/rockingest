import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  normalizeAspectDegrees,
  normalizeFontGrade,
  normalizeFrenchSportGrade,
  normalizeHuecoGrade,
  normalizeLengthMeters
} from "./normalization.js";
import { CandidatePayloadSchema } from "./schemas.js";

describe("grade normalization", () => {
  it("normalizes French sport grades", () => {
    assert.deepEqual(normalizeFrenchSportGrade(" 6B+ "), {
      kind: "grade",
      raw: " 6B+ ",
      system: "french_sport",
      normalized: "6b+",
      confidence: 0.98
    });
  });

  it("normalizes Font boulder grades", () => {
    assert.deepEqual(normalizeFontGrade("font 7a+"), {
      kind: "grade",
      raw: "font 7a+",
      system: "font_boulder",
      normalized: "7A+",
      confidence: 0.98
    });
  });

  it("retains explicit Hueco grades without converting their scale or inferring Roman grades", () => {
    for (const [raw, normalized] of [[" vb ", "VB"], ["V0-", "V0-"], ["Hueco: v4+", "V4+"], ["V17", "V17"]]) {
      assert.deepEqual(normalizeHuecoGrade(raw!), { kind: "grade", raw, system: "hueco_boulder", normalized, confidence: 0.98 });
    }
    for (const raw of ["", "4", "7A", "VI", "V18", "V01", "V1 0", "V-1", "V3/V4", "V4 highball"]) {
      assert.equal(normalizeHuecoGrade(raw).kind, "unrecognized", raw);
    }
    assert.equal(normalizeFontGrade("V4").kind, "unrecognized");
    const field = { raw: "Synthetic test problem", value: "Synthetic test problem", confidence: 0.8 };
    const hueco = CandidatePayloadSchema.safeParse({ entityType: "boulder_problem", name: field, gradeSystem: "hueco_boulder" });
    assert.equal(hueco.success, true, JSON.stringify(hueco));
    const legacy = CandidatePayloadSchema.parse({ entityType: "boulder_problem", name: field });
    assert.equal("gradeSystem" in legacy && legacy.gradeSystem, "font_boulder");
  });
});

describe("field normalization", () => {
  it("normalizes metric and imperial lengths", () => {
    assert.deepEqual(normalizeLengthMeters("25m"), {
      raw: "25m",
      meters: 25,
      confidence: 0.9
    });
    assert.deepEqual(normalizeLengthMeters("100 ft"), {
      raw: "100 ft",
      meters: 30.48,
      confidence: 0.9
    });
  });

  it("normalizes aspects", () => {
    assert.deepEqual(normalizeAspectDegrees("SW"), {
      raw: "SW",
      degrees: 225,
      confidence: 0.95
    });
    assert.deepEqual(normalizeAspectDegrees("270"), {
      raw: "270",
      degrees: 270,
      confidence: 0.85
    });
  });
});
