import type { ConfirmedEditionDate, FieldObservation, FieldResolution, IdentityContext } from "./reconciliation.js";

/** Identity normalization deliberately never sees a grade or other route observation. */
export function normalizeIdentityName(name: string): string {
  return name.normalize("NFKD").replace(/\p{M}/gu, "").toLocaleLowerCase("und")
    .replace(/ß/gu, "ss").replace(/ς/gu, "σ").replace(/[^\p{L}\p{N}\s]/gu, "")
    .replace(/\s+/gu, " ").trim();
}

export function nameSimilarity(left: string, right: string): number {
  const a = [...normalizeIdentityName(left)];
  const b = [...normalizeIdentityName(right)];
  if (!a.length || !b.length) return 0;
  let previous = Array.from({ length: b.length + 1 }, (_, index) => index);
  for (let i = 1; i <= a.length; i += 1) {
    const current = [i];
    for (let j = 1; j <= b.length; j += 1) {
      current[j] = Math.min((current[j - 1] ?? 0) + 1, (previous[j] ?? 0) + 1,
        (previous[j - 1] ?? 0) + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    previous = current;
  }
  return 1 - (previous[b.length] ?? 0) / Math.max(a.length, b.length);
}

export interface IdentityCandidate {
  id: string;
  sourceDocumentId: string;
  entityType: string;
  name: string;
  identity: IdentityContext;
}
export interface IdentityMatch {
  leftCandidateId: string;
  rightCandidateId: string;
  status: "unique_match" | "needs_match_review" | "no_match";
  basis: string;
  similarity: number;
}

function hierarchyKey(identity: IdentityContext): string {
  return JSON.stringify(identity.hierarchy.map(({ kind, name }) => [normalizeIdentityName(kind), normalizeIdentityName(name)]));
}
function sourceContextKey(candidate: IdentityCandidate): string {
  return JSON.stringify([candidate.sourceDocumentId, candidate.entityType, hierarchyKey(candidate.identity),
    normalizeIdentityName(candidate.identity.section ?? ""), normalizeIdentityName(candidate.identity.subsection ?? "")]);
}
export function compatibleHierarchy(a: IdentityCandidate, b: IdentityCandidate): boolean {
  if (!a.identity.hierarchyCertain || !b.identity.hierarchyCertain) return false;
  if (!a.identity.hierarchy.length && a.entityType !== "area") return false;
  if (hierarchyKey(a.identity) !== hierarchyKey(b.identity)) return false;
  // Explicit subdivisions are never silently discarded to make a match possible.
  if (normalizeIdentityName(a.identity.section ?? "") !== normalizeIdentityName(b.identity.section ?? "") ||
      normalizeIdentityName(a.identity.subsection ?? "") !== normalizeIdentityName(b.identity.subsection ?? "")) return false;
  if (a.identity.routeType && b.identity.routeType && a.identity.routeType !== b.identity.routeType) return false;
  return true;
}
const safetyTypes = new Set(["access", "hazard", "access_note", "hazard_note"]);
export function isSafetySensitive(entityType: string): boolean { return safetyTypes.has(entityType); }

function preliminaryMatch(left: IdentityCandidate, right: IdentityCandidate): IdentityMatch {
  const result = { leftCandidateId: left.id, rightCandidateId: right.id, similarity: nameSimilarity(left.name, right.name) };
  const no = (basis: string): IdentityMatch => ({ ...result, status: "no_match", basis });
  if (left.sourceDocumentId === right.sourceDocumentId) return no("same_source_document");
  if (left.entityType !== right.entityType) return no("different_entity_type");
  if (!compatibleHierarchy(left, right)) {
    return { ...result, status: result.similarity >= 0.7 ? "needs_match_review" : "no_match", basis: "incompatible_or_uncertain_hierarchy" };
  }
  if (isSafetySensitive(left.entityType)) {
    const topic = normalizeIdentityName(left.identity.topic ?? "");
    const text = normalizedValue(left.identity.safetyText ?? "");
    if (!topic || !left.identity.safetyText || topic !== normalizeIdentityName(right.identity.topic ?? "") ||
        text !== normalizedValue(right.identity.safetyText ?? "")) return no("safety_topic_or_text_differs");
    return { ...result, status: "unique_match", basis: "identical_safety_topic_and_text" };
  }
  if (normalizeIdentityName(left.name) && normalizeIdentityName(left.name) === normalizeIdentityName(right.name)) {
    return { ...result, status: "unique_match", basis: "unique_exact_normalized_name" };
  }
  const a = left.identity;
  const b = right.identity;
  const previousAnchor = Boolean(a.previousName && b.previousName && normalizeIdentityName(a.previousName) === normalizeIdentityName(b.previousName));
  const nextAnchor = Boolean(a.nextName && b.nextName && normalizeIdentityName(a.nextName) === normalizeIdentityName(b.nextName));
  const equalLabel = Boolean(a.sourceLabel && b.sourceLabel && normalizeIdentityName(a.sourceLabel) === normalizeIdentityName(b.sourceLabel));
  if (result.similarity >= 0.7 && equalLabel && (previousAnchor || nextAnchor)) {
    return { ...result, status: "unique_match", basis: "label_and_adjacent_anchor" };
  }
  if (result.similarity >= 0.92 && !a.sourceLabel && !b.sourceLabel && previousAnchor && nextAnchor) {
    return { ...result, status: "unique_match", basis: "two_ordering_anchors" };
  }
  return { ...result, status: result.similarity >= 0.7 ? "needs_match_review" : "no_match", basis: "insufficient_identity_anchors" };
}

/** Each document pair must have a unique reciprocal alignment; no greedy match can hide a competitor. */
export function matchCandidates(candidates: readonly IdentityCandidate[]): IdentityMatch[] {
  if (candidates.length > 1000) throw new Error("Candidate matching is bounded to 1000 candidates per batch");
  const duplicateKeys = new Map<string, number>();
  for (const candidate of candidates) {
    const key = `${sourceContextKey(candidate)}:${normalizeIdentityName(candidate.name)}`;
    duplicateKeys.set(key, (duplicateKeys.get(key) ?? 0) + 1);
  }
  const byId = new Map(candidates.map((candidate) => [candidate.id, candidate]));
  const matches: IdentityMatch[] = [];
  for (let i = 0; i < candidates.length; i += 1) {
    for (let j = i + 1; j < candidates.length; j += 1) {
      const left = candidates[i]; const right = candidates[j];
      if (!left || !right || left.sourceDocumentId === right.sourceDocumentId || left.entityType !== right.entityType) continue;
      const match = preliminaryMatch(left, right);
      if (match.status === "no_match") continue;
      if ((duplicateKeys.get(`${sourceContextKey(left)}:${normalizeIdentityName(left.name)}`) ?? 0) > 1 ||
          (duplicateKeys.get(`${sourceContextKey(right)}:${normalizeIdentityName(right.name)}`) ?? 0) > 1) {
        match.status = "needs_match_review"; match.basis = "duplicate_name_in_source_context";
      }
      matches.push(match);
    }
  }
  const competitors = new Map<string, number>();
  // Plausible competing alignments count even if their final status already requires review.
  for (const match of matches) {
    const left = byId.get(match.leftCandidateId)!; const right = byId.get(match.rightCandidateId)!;
    if (!compatibleHierarchy(left, right)) continue;
    for (const key of [`${left.id}:${right.sourceDocumentId}`, `${right.id}:${left.sourceDocumentId}`]) {
      competitors.set(key, (competitors.get(key) ?? 0) + 1);
    }
  }
  return matches.map((match) => {
    const left = byId.get(match.leftCandidateId)!; const right = byId.get(match.rightCandidateId)!;
    if (match.status === "unique_match" && ((competitors.get(`${left.id}:${right.sourceDocumentId}`) ?? 0) > 1 ||
        (competitors.get(`${right.id}:${left.sourceDocumentId}`) ?? 0) > 1)) {
      return { ...match, status: "needs_match_review", basis: "competing_alignment" };
    }
    return match;
  });
}

export function canonicalEvidenceJson(value: unknown): string {
  if (value === null || typeof value !== "object") {
    const result = JSON.stringify(value);
    if (result === undefined) throw new Error("Evidence cannot contain undefined values");
    return result;
  }
  if (Array.isArray(value)) return `[${value.map(canonicalEvidenceJson).join(",")}]`;
  return `{${Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)
    .map(([key, item]) => `${JSON.stringify(key)}:${canonicalEvidenceJson(item)}`).join(",")}}`;
}

/** Field values retain punctuation: 6A, 6A+ and -10 are different observations. */
export function normalizedValue(value: unknown): string {
  if (typeof value === "string") return canonicalEvidenceJson(value.normalize("NFKC").toLocaleLowerCase("und").replace(/\s+/gu, " ").trim());
  return canonicalEvidenceJson(value);
}

export function editionDateInterval(date: ConfirmedEditionDate): [number, number] {
  const [year = 0, month = 1, day = 1] = date.value.split("-").map(Number);
  const start = Date.UTC(year, month - 1, day);
  const end = date.precision === "year" ? Date.UTC(year + 1, 0, 1) - 1
    : date.precision === "month" ? Date.UTC(year, month, 1) - 1 : start + 86_400_000 - 1;
  return [start, end];
}
export interface ActivePriorityPolicy {
  id: string;
  policyId: string;
  version: number;
  locationPath: string[];
  entityType: string | null;
  field: string | null;
  sourceWorkIds: string[];
}
function pathPrefix(prefix: readonly string[], path: readonly string[]): boolean {
  return prefix.length <= path.length && prefix.every((part, index) => normalizeIdentityName(part) === normalizeIdentityName(path[index] ?? ""));
}
function moreSpecific(a: ActivePriorityPolicy, b: ActivePriorityPolicy): boolean {
  return pathPrefix(b.locationPath, a.locationPath) && (b.entityType === null || b.entityType === a.entityType) &&
    (b.field === null || b.field === a.field) &&
    (a.locationPath.length > b.locationPath.length || (a.entityType !== null && b.entityType === null) || (a.field !== null && b.field === null));
}
export function resolveField(
  observations: readonly FieldObservation[],
  context: { field: string; entityType: string; locationPath: string[]; policies: readonly ActivePriorityPolicy[] }
): FieldResolution {
  const alternatives = [...observations];
  const citationIds = [...new Set(alternatives.flatMap((observation) => observation.citationIds))].sort();
  const unresolved: FieldResolution = { field: context.field, status: "unresolved", basis: "unresolved", alternatives,
    selectedObservationIds: [], citationIds, policyVersionIds: [] };
  if (!alternatives.length) return unresolved;
  const values = new Set(alternatives.map((observation) => normalizedValue(observation.normalizedValue ?? observation.value)));
  const resolved = (basis: FieldResolution["basis"], selected: FieldObservation[], value: unknown, policyVersionIds: string[] = []): FieldResolution => ({
    ...unresolved, status: "resolved", basis, value, selectedObservationIds: selected.map((item) => item.id), policyVersionIds
  });
  if (values.size === 1) return resolved("shared_value", alternatives, alternatives[0]!.value);
  if (alternatives.every((observation) => observation.mode === "set" && Array.isArray(observation.value))) {
    const union = new Map<string, unknown>();
    for (const observation of alternatives) for (const value of observation.value as unknown[]) union.set(normalizedValue(value), value);
    return resolved("complementary", alternatives, [...union.values()]);
  }
  if (alternatives.every((observation) => observation.confirmedDate !== null && observation.editionAssertionId !== null)) {
    const winners = alternatives.filter((candidate) => {
      const [start] = editionDateInterval(candidate.confirmedDate!);
      return alternatives.every((other) => other.sourceDocumentId === candidate.sourceDocumentId ||
        start > editionDateInterval(other.confirmedDate!)[1]);
    });
    const winningSources = new Set(winners.map((winner) => winner.sourceDocumentId));
    if (winningSources.size === 1 && new Set(winners.map((winner) => normalizedValue(winner.normalizedValue ?? winner.value))).size === 1) {
      return resolved("latest_confirmed_edition", winners, winners[0]!.value);
    }
  }
  const applicable = context.policies.filter((policy) => pathPrefix(policy.locationPath, context.locationPath) &&
    (policy.entityType === null || policy.entityType === context.entityType) && (policy.field === null || policy.field === context.field));
  const specific = applicable.filter((policy) => !applicable.some((other) => moreSpecific(other, policy)));
  if (specific.length) {
    const winners = specific.map((policy) => {
      const ranks = alternatives.map((observation) => observation.sourceWorkId ? policy.sourceWorkIds.indexOf(observation.sourceWorkId) : -1);
      const ranked = ranks.filter((rank) => rank >= 0);
      if (!ranked.length) return [];
      const best = Math.min(...ranked);
      const selected = alternatives.filter((_, index) => ranks[index] === best);
      if (new Set(selected.map((winner) => winner.sourceDocumentId)).size !== 1 ||
          new Set(selected.map((winner) => normalizedValue(winner.normalizedValue ?? winner.value))).size !== 1) return [];
      return selected;
    });
    if (winners.every((winner) => winner.length > 0) &&
        new Set(winners.map((winner) => winner[0]!.sourceDocumentId)).size === 1) {
      return resolved("configured_priority", winners[0]!, winners[0]![0]!.value, specific.map((policy) => policy.id));
    }
  }
  return unresolved;
}

export function splitMembership(
  memberIds: readonly string[], groups: readonly string[][],
  input: { previouslySubmitted: boolean; survivorGroupIndex?: number }
): { survivorGroupIndex: number; groups: string[][] } {
  if (groups.length < 2 || groups.length > 20 || groups.some((group) => group.length === 0)) throw new Error("A split requires 2–20 nonempty groups");
  const partition = groups.flat();
  if (partition.length !== memberIds.length || new Set(partition).size !== partition.length ||
      partition.some((member) => !memberIds.includes(member))) throw new Error("Split groups must partition the exact current membership");
  if (input.previouslySubmitted && input.survivorGroupIndex === undefined) throw new Error("A submitted cluster requires explicit survivor selection");
  const survivorGroupIndex = input.survivorGroupIndex ?? groups.findIndex((group) => group.includes([...memberIds].sort()[0]!));
  if (survivorGroupIndex < 0 || survivorGroupIndex >= groups.length) throw new Error("Invalid survivor group index");
  return { survivorGroupIndex, groups: groups.map((group) => [...group]) };
}
