import { describe, expect, it } from "vitest";
import type { CatalogSearchResult } from "./api.js";
import { buildCatalogSelection, catalogMappingRule, supportedEntityType } from "./catalogMapping.js";

function result(overrides: Partial<CatalogSearchResult>): CatalogSearchResult {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    entityKind: "PLACE",
    placeKind: "AREA",
    name: "Serra Azul",
    ancestors: [],
    visibility: "MEMBERS",
    version: 3,
    updatedAt: "2026-08-18T12:00:00.000Z",
    rank: 1,
    ...overrides
  };
}

describe("Catalog mapping", () => {
  it("defines only the four version-one ingest entity mappings", () => {
    expect(supportedEntityType("area")).toBe(true);
    expect(supportedEntityType("boulder_problem")).toBe(true);
    expect(supportedEntityType("sport_route")).toBe(false);
    expect(catalogMappingRule("sector").parentPlaceKinds).toEqual(["CRAG"]);
  });

  it("builds exact create and update selections", () => {
    expect(buildCatalogSelection("area", { visibility: "MEMBERS" })).toEqual({ visibility: "MEMBERS" });
    expect(buildCatalogSelection("crag", {
      visibility: "PUBLIC",
      parent: result({ placeKind: "AREA" }),
      target: result({
        id: "22222222-2222-4222-8222-222222222222",
        placeKind: "CRAG",
        version: 7
      })
    })).toEqual({
      visibility: "PUBLIC",
      parentCatalogEntityId: "11111111-1111-4111-8111-111111111111",
      targetCatalogEntityId: "22222222-2222-4222-8222-222222222222",
      baseCatalogVersion: 7
    });
  });

  it("rejects missing or mismatched hierarchy choices", () => {
    expect(() => buildCatalogSelection("sector", { visibility: "PRIVATE" })).toThrow(/required/u);
    expect(() => buildCatalogSelection("boulder_problem", {
      visibility: "MEMBERS",
      parent: result({ placeKind: "AREA" })
    })).toThrow(/wrong Catalog hierarchy/u);
    expect(() => buildCatalogSelection("area", {
      visibility: "MEMBERS",
      target: result({ entityKind: "PROBLEM", placeKind: undefined })
    })).toThrow(/wrong Catalog kind/u);
  });
});
