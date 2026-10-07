import { expect, test } from "vitest";
import { rankCatalogMatches, type CatalogMatch } from "./catalogMatchRanking.js";

test("prior acceptance, exact name, compatible kind and ancestors rank independently of grade", () => {
  const item = (id: string, name: string, extra = {}) => ({ id, name, entityKind: "PLACE", placeKind: "BOULDER", ancestors: [{ name: "North" }], rank: 1, gradeValue: "V4", ...extra });
  const values = [item("weak", "Similar rock", { rank: 100 }), item("wrong-place", "Rock", { ancestors: [{ name: "South" }] }),
    item("wrong-kind", "Rock", { placeKind: "CRAG" }), item("best-name", " Rock ", { gradeValue: "V9" }), item("accepted", "Previous rock")];
  const context = { name: "rock", entityKind: "PLACE", placeKind: "BOULDER", ancestors: ["North"], acceptedEntityId: "accepted" };
  expect(rankCatalogMatches(values, context).map(value => value.id)).toEqual(["accepted", "best-name", "wrong-place", "wrong-kind", "weak"]);
  expect(rankCatalogMatches(values.map(value => ({ ...value, gradeValue: "V0" })), context).map(value => value.id)).toEqual(rankCatalogMatches(values, context).map(value => value.id));
  expect(values[0]!.id).toBe("weak");
  expect(rankCatalogMatches(values as CatalogMatch[], { ...context, acceptedEntityId: "absent" })).toHaveLength(5);
});

test("exact grade and scale break only otherwise equal display ranks", () => {
  const item = (id: string, extra = {}) => ({ id, name: "Árvore!", entityKind: "PROBLEM", ancestors: [{ name: "Nórte" }], rank: 1, gradeSystem: "hueco_boulder", gradeValue: "V8", ...extra });
  const values = [item("unrelated", { name: "Another name", rank: 100 }), item("different-grade", { gradeValue: "V7", rank: 20 }),
    item("different-scale", { gradeSystem: "font_boulder", rank: 30 }), item("equal-grade"), item("accepted", { name: "Old name", gradeValue: "V0" })];
  const context = { name: "arvore", ancestors: ["Norte"], entityKind: "PROBLEM", gradeSystem: "hueco_boulder", gradeValue: "V8", acceptedEntityId: "accepted" };
  expect(rankCatalogMatches(values, context).map(value => value.id)).toEqual(["accepted", "equal-grade", "different-scale", "different-grade", "unrelated"]);
  expect(rankCatalogMatches(values, { ...context, gradeSystem: undefined }).map(value => value.id)).toEqual(["accepted", "different-scale", "different-grade", "equal-grade", "unrelated"]);
});
