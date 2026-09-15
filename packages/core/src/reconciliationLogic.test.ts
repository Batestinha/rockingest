import assert from "node:assert/strict";
import test from "node:test";
import { ConfirmedEditionDateSchema, type FieldObservation, type IdentityContext } from "./reconciliation.js";
import { editionDateInterval, matchCandidates, normalizeIdentityName, normalizedValue, resolveField, splitMembership, type IdentityCandidate } from "./reconciliationLogic.js";

const id = (value: number) => `00000000-0000-4000-8000-${String(value).padStart(12, "0")}`;
const identity: IdentityContext = { hierarchy: [{ kind: "crag", name: "Pedra do Urso" }], hierarchyCertain: true, citationIds: ["citation:pedra"] };
const candidate = (value: number, source: number, name: string, extra: Partial<IdentityContext> = {}): IdentityCandidate => ({
  id: id(value), sourceDocumentId: id(source), entityType: "boulder_problem", name, identity: { ...identity, ...extra }
});
const observation = (value: number, source: number, grade: string, date: FieldObservation["confirmedDate"] = null): FieldObservation => ({
  id: id(value), candidateId: id(value + 100), sourceDocumentId: id(source), sourceWorkId: id(source + 100), editionAssertionId: date ? id(source + 200) : null,
  confirmedDate: date, field: "grade", value: grade, mode: "scalar", citationIds: [`citation:${source}`], origin: "deterministic", sourceContext: {}
});
const resolve = (items: FieldObservation[]) => resolveField(items, { field: "grade", entityType: "boulder_problem", locationPath: ["Pedra do Urso"], policies: [] });

test("identity folds accents, Unicode ligatures/case and punctuation but retains word boundaries", () => {
  assert.equal(normalizeIdentityName("  Árvore—São  João! "), "arvoresao joao");
  assert.equal(normalizeIdentityName("Straße ﬀ Σς"), "strasse ff σσ");
});
test("field normalization preserves grade punctuation and signed measurements", () => {
  assert.notEqual(normalizedValue("6A"), normalizedValue("6A+"));
  assert.notEqual(normalizedValue(-10), normalizedValue(10));
});
test("Pedra: Mecosdino identity is independent of grades", () => {
  const matches = matchCandidates([candidate(1, 10, "Mecosdino"), candidate(2, 20, "Mecosdino")]);
  assert.equal(matches[0]?.status, "unique_match");
  const result = resolve([observation(3, 10, "V7", { precision: "year", value: "2018" }), observation(4, 20, "V8", { precision: "year", value: "2022" })]);
  assert.equal(result.value, "V8"); assert.equal(result.basis, "latest_confirmed_edition");
  assert.deepEqual(result.alternatives.map((item) => item.value), ["V7", "V8"]); assert.equal(result.citationIds.length, 2);
});
test("Pedra: Bruce Loe/Lee aligns only with the label and a neighbouring exact anchor", () => {
  const a = candidate(1, 10, "Bruce Loe", { sourceLabel: "9", previousName: "Mecosdino" });
  const b = candidate(2, 20, "Bruce Lee", { sourceLabel: "9", previousName: "Mecosdino" });
  assert.equal(matchCandidates([a, b])[0]?.basis, "label_and_adjacent_anchor");
  assert.equal(matchCandidates([a, { ...b, identity: { ...b.identity, previousName: "Different" } }])[0]?.status, "needs_match_review");
});
test("genuinely different routes 10 and 11 remain distinct", () => {
  assert.deepEqual(matchCandidates([candidate(1, 10, "Mecosdino"), candidate(2, 20, "Bruce Lee"), candidate(3, 20, "Tsunami", { sourceLabel: "10" }), candidate(4, 20, "Sol Nascente", { sourceLabel: "11" })]), []);
});
test("different subsectors and uncertain hierarchy cannot automatically align", () => {
  const a = candidate(1, 10, "Mecosdino", { subsection: "North" });
  const b = candidate(2, 20, "Mecosdino", { subsection: "South" });
  assert.equal(matchCandidates([a, b])[0]?.status, "needs_match_review");
  assert.equal(matchCandidates([candidate(3, 30, "A"), candidate(4, 40, "A", { hierarchyCertain: false })])[0]?.status, "needs_match_review");
});
test("duplicate source names and competing alignments require review", () => {
  const matches = matchCandidates([candidate(1, 10, "Bruce Lee"), candidate(2, 10, "Bruce Lee"), candidate(3, 20, "Bruce Lee")]);
  assert.equal(matches.length, 2); assert.ok(matches.every((match) => match.status === "needs_match_review"));
});
test("repeated parser runs of one document are never independent identity matches", () => {
  assert.deepEqual(matchCandidates([candidate(1, 10, "Mecosdino"), candidate(2, 10, "Mecosdino")]), []);
});
test("safety near-text does not cluster, while exact structured topic/text can", () => {
  const a = { ...candidate(1, 10, "Access", { topic: "nesting", safetyText: "Closed in spring" }), entityType: "access_note" };
  const b = { ...candidate(2, 20, "Access", { topic: "nesting", safetyText: "Closed in spring?" }), entityType: "access_note" };
  assert.deepEqual(matchCandidates([a, b]), []);
  assert.equal(matchCandidates([a, { ...b, identity: { ...b.identity, safetyText: "Closed in spring" } }])[0]?.basis, "identical_safety_topic_and_text");
});
test("year precision cannot defeat another date within that year", () => {
  const result = resolve([observation(1, 10, "V7", { precision: "year", value: "2022" }), observation(2, 20, "V8", { precision: "day", value: "2022-12-31" })]);
  assert.equal(result.status, "unresolved"); assert.equal(result.basis, "unresolved");
});
test("missing or tied dates cannot pick a conflicting edition", () => {
  assert.equal(resolve([observation(1, 10, "V7"), observation(2, 20, "V8", { precision: "day", value: "2022-12-31" })]).status, "unresolved");
  assert.equal(resolve([observation(1, 10, "V7", { precision: "year", value: "2022" }), observation(2, 20, "V8", { precision: "year", value: "2022" })]).status, "unresolved");
});
test("same normalized values retain every source citation", () => {
  const result = resolve([observation(1, 10, "v8"), observation(2, 20, " V8 ")]);
  assert.equal(result.status, "resolved"); assert.equal(result.basis, "shared_value"); assert.equal(result.citationIds.length, 2);
});
test("complementary sets combine without treating omission as deletion", () => {
  const result = resolve([{ ...observation(1, 10, ""), mode: "set", value: ["granite", "shade"] }, { ...observation(2, 20, ""), mode: "set", value: ["granite"] }]);
  assert.deepEqual(result.value, ["granite", "shade"]); assert.equal(result.basis, "complementary");
});
test("policy specificity selects a unique work and retains applicable policy evidence", () => {
  const items = [observation(1, 10, "V7"), observation(2, 20, "V8")];
  const policies = [
    { id: id(1000), policyId: id(2000), version: 1, locationPath: [], entityType: null, field: null, sourceWorkIds: [id(110), id(120)] },
    { id: id(1001), policyId: id(2001), version: 1, locationPath: ["Pedra do Urso"], entityType: "boulder_problem", field: "grade", sourceWorkIds: [id(120), id(110)] }
  ];
  const result = resolveField(items, { field: "grade", entityType: "boulder_problem", locationPath: ["Pedra do Urso"], policies });
  assert.equal(result.value, "V8"); assert.deepEqual(result.policyVersionIds, [id(1001)]);
});
test("incomparable policy scopes with different winners remain unresolved", () => {
  const items = [observation(1, 10, "V7"), observation(2, 20, "V8")];
  const policies = [
    { id: id(1000), policyId: id(2000), version: 1, locationPath: ["Pedra do Urso"], entityType: null, field: null, sourceWorkIds: [id(110)] },
    { id: id(1001), policyId: id(2001), version: 1, locationPath: [], entityType: "boulder_problem", field: "grade", sourceWorkIds: [id(120)] }
  ];
  assert.equal(resolveField(items, { field: "grade", entityType: "boulder_problem", locationPath: ["Pedra do Urso"], policies }).status, "unresolved");
});
test("submitted split requires an explicit survivor and an exact disjoint partition", () => {
  assert.throws(() => splitMembership(["a", "b"], [["a"], ["b"]], { previouslySubmitted: true }), /survivor/);
  assert.deepEqual(splitMembership(["a", "b"], [["a"], ["b"]], { previouslySubmitted: true, survivorGroupIndex: 1 }), { groups: [["a"], ["b"]], survivorGroupIndex: 1 });
  assert.throws(() => splitMembership(["a", "b"], [["a"], ["a"]], { previouslySubmitted: false }), /partition/);
});
test("date precision validates calendars and captures the whole stated interval", () => {
  assert.equal(ConfirmedEditionDateSchema.safeParse({ precision: "day", value: "2023-02-29" }).success, false);
  assert.equal(ConfirmedEditionDateSchema.safeParse({ precision: "year", value: "2024-02" }).success, false);
  assert.equal(ConfirmedEditionDateSchema.safeParse({ precision: "day", value: "2024-02-29" }).success, true);
  assert.equal(editionDateInterval({ precision: "month", value: "2024-02" })[1], Date.UTC(2024, 2, 1) - 1);
});
