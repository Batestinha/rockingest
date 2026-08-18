import {
  type CandidatePayload,
  type SourceCitation,
  normalizeAspectDegrees,
  normalizeFontGrade,
  normalizeFrenchSportGrade
} from "@climbing-guide/core";

export type QueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

export interface CandidateForPromotion {
  id: string;
  sourceDocumentId: string;
  sourcePageId?: string | null;
  entityType: string;
  payload: CandidatePayload;
  sourceCitations: unknown[];
}

export interface PromotionResult {
  canonicalTable: string;
  canonicalId: string;
  promoted: boolean;
}

interface CanonicalTarget {
  areaId?: string | null;
  cragId?: string | null;
  sectorId?: string | null;
  wallId?: string | null;
  routeId?: string | null;
}

interface FieldCitation {
  fieldName?: string;
  citation: SourceCitation;
}

export class PromotionBlockedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PromotionBlockedError";
  }
}

function requireString(value: unknown, description: string): string {
  if (typeof value !== "string" || !value.trim()) {
    throw new PromotionBlockedError(`${description} is required for promotion.`);
  }
  return value.trim();
}

function payloadRecord(payload: CandidatePayload): Record<string, unknown> {
  return payload as unknown as Record<string, unknown>;
}

function fieldRecord(payload: CandidatePayload | Record<string, unknown>, key: string): Record<string, unknown> | null {
  const value = (payload as Record<string, unknown>)[key];
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function fieldValue(payload: CandidatePayload | Record<string, unknown>, key: string): unknown {
  const field = fieldRecord(payload, key);
  if (field && "value" in field) {
    return field.value;
  }
  return (payload as Record<string, unknown>)[key];
}

function fieldString(payload: CandidatePayload | Record<string, unknown>, key: string): string | undefined {
  const value = fieldValue(payload, key);
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function fieldNumber(payload: CandidatePayload | Record<string, unknown>, key: string): number | undefined {
  const value = fieldValue(payload, key);
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function rawString(payload: CandidatePayload | Record<string, unknown>, key: string): string | undefined {
  const field = fieldRecord(payload, key);
  const raw = field?.raw;
  if (typeof raw === "string" && raw.trim()) {
    return raw.trim();
  }
  return fieldString(payload, key);
}

function normalizedString(payload: CandidatePayload | Record<string, unknown>, key: string): string | undefined {
  const field = fieldRecord(payload, key);
  const normalized = field?.normalizedValue;
  return typeof normalized === "string" && normalized.trim() ? normalized.trim() : undefined;
}

function sourceCitation(value: unknown): SourceCitation | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as SourceCitation;
}

function collectFieldCitations(value: unknown, prefix = ""): FieldCitation[] {
  if (!value || typeof value !== "object") {
    return [];
  }

  if (Array.isArray(value)) {
    return value.flatMap((item, index) => collectFieldCitations(item, prefix ? `${prefix}.${index}` : String(index)));
  }

  const record = value as Record<string, unknown>;
  const citation = sourceCitation(record.citation);
  const ownCitation = citation && prefix ? [{ fieldName: prefix, citation }] : [];
  const childCitations = Object.entries(record).flatMap(([key, child]) => {
    if (key === "citation") {
      return [];
    }
    const childPrefix = prefix ? `${prefix}.${key}` : key;
    return collectFieldCitations(child, childPrefix);
  });

  return [...ownCitation, ...childCitations];
}

function collectCandidateCitations(candidate: CandidateForPromotion): FieldCitation[] {
  const citations = collectFieldCitations(candidate.payload);
  for (const citation of candidate.sourceCitations) {
    const parsed = sourceCitation(citation);
    if (parsed) {
      citations.push({ citation: parsed });
    }
  }

  const fallback: SourceCitation = {
    sourceDocumentId: candidate.sourceDocumentId,
    ...(candidate.sourcePageId ? { sourcePageId: candidate.sourcePageId } : {})
  };
  if (!citations.length) {
    citations.push({ citation: fallback });
  }

  const seen = new Set<string>();
  return citations.filter((item) => {
    const key = JSON.stringify([item.fieldName ?? null, item.citation]);
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

async function existingPromotion(client: QueryClient, candidateId: string): Promise<PromotionResult | null> {
  const result = await client.query(
    `
      SELECT
        canonical_table AS "canonicalTable",
        canonical_id AS "canonicalId"
      FROM review_decisions
      WHERE candidate_entity_id = $1
        AND canonical_table IS NOT NULL
        AND canonical_id IS NOT NULL
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [candidateId]
  );
  if (!result.rowCount) {
    return null;
  }
  const row = result.rows[0];
  if (typeof row?.canonicalTable !== "string" || typeof row.canonicalId !== "string") {
    return null;
  }
  return {
    canonicalTable: row.canonicalTable,
    canonicalId: row.canonicalId,
    promoted: false
  };
}

async function lookupArea(client: QueryClient, name?: string | null): Promise<string | null> {
  if (!name) {
    return null;
  }
  const result = await client.query(
    `
      SELECT id
      FROM areas
      WHERE lower(name) = lower($1)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name]
  );
  return typeof result.rows[0]?.id === "string" ? result.rows[0].id : null;
}

async function lookupCrag(client: QueryClient, name?: string | null): Promise<string | null> {
  if (!name) {
    return null;
  }
  const result = await client.query(
    `
      SELECT id
      FROM crags
      WHERE lower(name) = lower($1)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name]
  );
  return typeof result.rows[0]?.id === "string" ? result.rows[0].id : null;
}

async function lookupSector(client: QueryClient, name?: string | null): Promise<string | null> {
  if (!name) {
    return null;
  }
  const result = await client.query(
    `
      SELECT id
      FROM sectors
      WHERE lower(name) = lower($1)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name]
  );
  return typeof result.rows[0]?.id === "string" ? result.rows[0].id : null;
}

async function lookupWall(client: QueryClient, name?: string | null): Promise<string | null> {
  if (!name) {
    return null;
  }
  const result = await client.query(
    `
      SELECT id
      FROM walls
      WHERE lower(name) = lower($1)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name]
  );
  return typeof result.rows[0]?.id === "string" ? result.rows[0].id : null;
}

async function lookupRoute(client: QueryClient, name?: string | null): Promise<string | null> {
  if (!name) {
    return null;
  }
  const result = await client.query(
    `
      SELECT id
      FROM routes
      WHERE lower(name) = lower($1)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name]
  );
  return typeof result.rows[0]?.id === "string" ? result.rows[0].id : null;
}

async function findOrCreateArea(
  client: QueryClient,
  input: { name: string; parentAreaId?: string | null; notes?: string | null }
): Promise<string> {
  const existing = await client.query(
    `
      SELECT id
      FROM areas
      WHERE lower(name) = lower($1)
        AND (($2::uuid IS NULL AND parent_area_id IS NULL) OR parent_area_id = $2::uuid)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [input.name, input.parentAreaId ?? null]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return existing.rows[0].id;
  }

  const inserted = await client.query(
    `
      INSERT INTO areas (name, parent_area_id, notes)
      VALUES ($1, $2, $3)
      RETURNING id
    `,
    [input.name, input.parentAreaId ?? null, input.notes ?? null]
  );
  return requireString(inserted.rows[0]?.id, "Inserted area id");
}

async function findOrCreateCrag(
  client: QueryClient,
  input: { name: string; areaId?: string | null; orientationDegrees?: number | null; notes?: string | null }
): Promise<string> {
  const existing = await client.query(
    `
      SELECT id
      FROM crags
      WHERE lower(name) = lower($1)
        AND (($2::uuid IS NULL AND area_id IS NULL) OR area_id = $2::uuid)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [input.name, input.areaId ?? null]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return existing.rows[0].id;
  }

  const inserted = await client.query(
    `
      INSERT INTO crags (area_id, name, orientation_degrees, notes)
      VALUES ($1, $2, $3, $4)
      RETURNING id
    `,
    [input.areaId ?? null, input.name, input.orientationDegrees ?? null, input.notes ?? null]
  );
  return requireString(inserted.rows[0]?.id, "Inserted crag id");
}

async function findOrCreateSector(
  client: QueryClient,
  input: { name: string; cragId: string; notes?: string | null }
): Promise<string> {
  const existing = await client.query(
    `
      SELECT id
      FROM sectors
      WHERE lower(name) = lower($1)
        AND crag_id = $2
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [input.name, input.cragId]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return existing.rows[0].id;
  }

  const inserted = await client.query(
    `
      INSERT INTO sectors (crag_id, name, notes)
      VALUES ($1, $2, $3)
      RETURNING id
    `,
    [input.cragId, input.name, input.notes ?? null]
  );
  return requireString(inserted.rows[0]?.id, "Inserted sector id");
}

async function findOrCreateWall(
  client: QueryClient,
  input: { name: string; sectorId: string; orientationDegrees?: number | null; notes?: string | null }
): Promise<string> {
  const existing = await client.query(
    `
      SELECT id
      FROM walls
      WHERE lower(name) = lower($1)
        AND sector_id = $2
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [input.name, input.sectorId]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return existing.rows[0].id;
  }

  const inserted = await client.query(
    `
      INSERT INTO walls (sector_id, name, orientation_degrees, notes)
      VALUES ($1, $2, $3, $4)
      RETURNING id
    `,
    [input.sectorId, input.name, input.orientationDegrees ?? null, input.notes ?? null]
  );
  return requireString(inserted.rows[0]?.id, "Inserted wall id");
}

function routeType(entityType: CandidatePayload["entityType"]): string {
  switch (entityType) {
    case "sport_route":
      return "sport";
    case "boulder_problem":
      return "boulder";
    case "multipitch_route":
      return "multipitch";
    default:
      return "unknown";
  }
}

function normalizedGrade(payload: CandidatePayload): string | null {
  const explicit = normalizedString(payload, "grade");
  if (explicit) {
    return explicit;
  }

  const grade = fieldString(payload, "grade");
  if (!grade) {
    return null;
  }

  if (payload.entityType === "boulder_problem") {
    const result = normalizeFontGrade(grade);
    return result.kind === "grade" ? result.normalized : null;
  }

  const result = normalizeFrenchSportGrade(grade);
  return result.kind === "grade" ? result.normalized : null;
}

function normalizedPitchGrade(payload: Record<string, unknown>): string | null {
  const explicit = normalizedString(payload, "grade");
  if (explicit) {
    return explicit;
  }

  const grade = fieldString(payload, "grade");
  if (!grade) {
    return null;
  }

  const result = normalizeFrenchSportGrade(grade);
  return result.kind === "grade" ? result.normalized : null;
}

function gradeSystem(payload: CandidatePayload): string | null {
  const value = fieldValue(payload, "gradeSystem");
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function orientationDegrees(payload: CandidatePayload): number | null {
  const aspect = fieldString(payload, "aspect");
  if (!aspect) {
    return null;
  }
  const normalized = normalizeAspectDegrees(aspect);
  return normalized.degrees ?? null;
}

async function resolveHierarchy(client: QueryClient, payload: CandidatePayload): Promise<CanonicalTarget> {
  const areaId = await lookupArea(client, fieldString(payload, "areaName"));
  const cragId = await lookupCrag(client, fieldString(payload, "cragName"));
  const sectorId = await lookupSector(client, fieldString(payload, "sectorName"));
  const wallId = await lookupWall(client, fieldString(payload, "wallName"));
  return { areaId, cragId, sectorId, wallId };
}

async function resolveTarget(client: QueryClient, payload: CandidatePayload): Promise<CanonicalTarget> {
  const explicit = await resolveHierarchy(client, payload);
  const targetName = fieldString(payload, "targetName");
  if (!targetName) {
    return explicit;
  }

  return {
    areaId: explicit.areaId ?? (await lookupArea(client, targetName)),
    cragId: explicit.cragId ?? (await lookupCrag(client, targetName)),
    sectorId: explicit.sectorId ?? (await lookupSector(client, targetName)),
    wallId: explicit.wallId ?? (await lookupWall(client, targetName)),
    routeId: await lookupRoute(client, targetName)
  };
}

async function promoteArea(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const parentName = fieldString(candidate.payload, "parentName");
  const parentAreaId = await lookupArea(client, parentName);
  const canonicalId = await findOrCreateArea(client, {
    name: requireString(fieldString(candidate.payload, "name"), "Area name"),
    parentAreaId,
    notes: fieldString(candidate.payload, "notes") ?? null
  });
  return { canonicalTable: "areas", canonicalId, promoted: true };
}

async function promoteCrag(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const areaName = fieldString(candidate.payload, "areaName");
  const areaId = areaName ? await findOrCreateArea(client, { name: areaName }) : null;
  const canonicalId = await findOrCreateCrag(client, {
    name: requireString(fieldString(candidate.payload, "name"), "Crag name"),
    areaId,
    orientationDegrees: orientationDegrees(candidate.payload),
    notes: fieldString(candidate.payload, "notes") ?? null
  });
  return { canonicalTable: "crags", canonicalId, promoted: true };
}

async function promoteSector(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const cragName = fieldString(candidate.payload, "cragName");
  if (!cragName) {
    throw new PromotionBlockedError("Sector promotion requires cragName.");
  }
  const cragId = await findOrCreateCrag(client, { name: cragName });
  const canonicalId = await findOrCreateSector(client, {
    name: requireString(fieldString(candidate.payload, "name"), "Sector name"),
    cragId,
    notes: fieldString(candidate.payload, "notes") ?? null
  });
  return { canonicalTable: "sectors", canonicalId, promoted: true };
}

async function promoteWall(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const sectorName = fieldString(candidate.payload, "sectorName");
  if (!sectorName) {
    throw new PromotionBlockedError("Wall promotion requires sectorName.");
  }
  const cragName = fieldString(candidate.payload, "cragName");
  if (!cragName) {
    const existingSectorId = await lookupSector(client, sectorName);
    if (!existingSectorId) {
      throw new PromotionBlockedError("Wall promotion requires cragName when sectorName does not already exist.");
    }
    const canonicalId = await findOrCreateWall(client, {
      name: requireString(fieldString(candidate.payload, "name"), "Wall name"),
      sectorId: existingSectorId,
      orientationDegrees: orientationDegrees(candidate.payload),
      notes: fieldString(candidate.payload, "notes") ?? null
    });
    return { canonicalTable: "walls", canonicalId, promoted: true };
  }

  const cragId = await findOrCreateCrag(client, { name: cragName });
  const sectorId = await findOrCreateSector(client, { name: sectorName, cragId });
  const canonicalId = await findOrCreateWall(client, {
    name: requireString(fieldString(candidate.payload, "name"), "Wall name"),
    sectorId,
    orientationDegrees: orientationDegrees(candidate.payload),
    notes: fieldString(candidate.payload, "notes") ?? null
  });
  return { canonicalTable: "walls", canonicalId, promoted: true };
}

async function findOrCreateRoute(
  client: QueryClient,
  candidate: CandidateForPromotion,
  target: CanonicalTarget
): Promise<string> {
  const payload = candidate.payload;
  const name = requireString(fieldString(payload, "name"), "Route name");
  const type = routeType(payload.entityType);
  const pitches = payloadRecord(payload).pitches;
  const pitchCount = payload.entityType === "multipitch_route" && Array.isArray(pitches) ? pitches.length : null;
  const existing = await client.query(
    `
      SELECT id
      FROM routes
      WHERE lower(name) = lower($1)
        AND route_type = $2
        AND (($3::uuid IS NULL AND area_id IS NULL) OR area_id = $3::uuid)
        AND (($4::uuid IS NULL AND crag_id IS NULL) OR crag_id = $4::uuid)
        AND (($5::uuid IS NULL AND sector_id IS NULL) OR sector_id = $5::uuid)
        AND (($6::uuid IS NULL AND wall_id IS NULL) OR wall_id = $6::uuid)
      ORDER BY created_at ASC
      LIMIT 1
    `,
    [name, type, target.areaId ?? null, target.cragId ?? null, target.sectorId ?? null, target.wallId ?? null]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return existing.rows[0].id;
  }

  const inserted = await client.query(
    `
      INSERT INTO routes (
        area_id,
        crag_id,
        sector_id,
        wall_id,
        route_type,
        name,
        raw_grade,
        grade_system,
        normalized_grade,
        length_meters,
        pitch_count,
        protection_summary,
        description,
        first_ascent,
        source_summary
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
      RETURNING id
    `,
    [
      target.areaId ?? null,
      target.cragId ?? null,
      target.sectorId ?? null,
      target.wallId ?? null,
      type,
      name,
      rawString(payload, "grade") ?? null,
      gradeSystem(payload),
      normalizedGrade(payload),
      fieldNumber(payload, "lengthMeters") ?? null,
      pitchCount,
      fieldString(payload, "protection") ?? null,
      fieldString(payload, "description") ?? null,
      fieldString(payload, "firstAscent") ?? null,
      {
        promotedFromCandidateId: candidate.id,
        sourceDocumentId: candidate.sourceDocumentId,
        sourcePageId: candidate.sourcePageId ?? null
      }
    ]
  );
  return requireString(inserted.rows[0]?.id, "Inserted route id");
}

async function writePitchesForRoute(client: QueryClient, routeId: string, payload: CandidatePayload): Promise<void> {
  const pitches = payloadRecord(payload).pitches;
  if (!Array.isArray(pitches)) {
    return;
  }

  for (const pitch of pitches) {
    if (!pitch || typeof pitch !== "object" || Array.isArray(pitch)) {
      continue;
    }
    const pitchRecord = pitch as Record<string, unknown>;
    const pitchNumber = fieldNumber(pitchRecord, "pitchNumber");
    if (!pitchNumber) {
      continue;
    }
    const existing = await client.query(
      `
        SELECT id
        FROM pitches
        WHERE route_id = $1
          AND pitch_number = $2
        LIMIT 1
      `,
      [routeId, pitchNumber]
    );
    if (existing.rowCount) {
      continue;
    }
    await client.query(
      `
        INSERT INTO pitches (
          route_id,
          pitch_number,
          name,
          raw_grade,
          grade_system,
          normalized_grade,
          length_meters,
          protection_summary,
          description
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
      `,
      [
        routeId,
        pitchNumber,
        fieldString(pitchRecord, "name") ?? null,
        rawString(pitchRecord, "grade") ?? null,
        "french_sport",
        normalizedPitchGrade(pitchRecord),
        fieldNumber(pitchRecord, "lengthMeters") ?? null,
        fieldString(pitchRecord, "protection") ?? null,
        fieldString(pitchRecord, "description") ?? null
      ]
    );
  }
}

async function promoteRoute(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const target = await resolveHierarchy(client, candidate.payload);
  const canonicalId = await findOrCreateRoute(client, candidate, target);
  await writePitchesForRoute(client, canonicalId, candidate.payload);
  return { canonicalTable: "routes", canonicalId, promoted: true };
}

async function promotePitch(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const routeName = fieldString(candidate.payload, "routeName");
  if (!routeName) {
    throw new PromotionBlockedError("Pitch promotion requires routeName.");
  }
  const routeId = (await lookupRoute(client, routeName)) ?? (await insertUnknownRoute(client, candidate, routeName));
  const pitchNumber = fieldNumber(candidate.payload, "pitchNumber");
  if (!pitchNumber) {
    throw new PromotionBlockedError("Pitch promotion requires pitchNumber.");
  }

  const existing = await client.query(
    `
      SELECT id
      FROM pitches
      WHERE route_id = $1
        AND pitch_number = $2
      LIMIT 1
    `,
    [routeId, pitchNumber]
  );
  if (typeof existing.rows[0]?.id === "string") {
    return { canonicalTable: "pitches", canonicalId: existing.rows[0].id, promoted: true };
  }

  const inserted = await client.query(
    `
      INSERT INTO pitches (
        route_id,
        pitch_number,
        name,
        raw_grade,
        grade_system,
        normalized_grade,
        length_meters,
        protection_summary,
        description
      )
      VALUES ($1, $2, $3, $4, 'french_sport', $5, $6, $7, $8)
      RETURNING id
    `,
    [
      routeId,
      pitchNumber,
      fieldString(candidate.payload, "name") ?? null,
      rawString(candidate.payload, "grade") ?? null,
      normalizedGrade(candidate.payload),
      fieldNumber(candidate.payload, "lengthMeters") ?? null,
      fieldString(candidate.payload, "protection") ?? null,
      fieldString(candidate.payload, "description") ?? null
    ]
  );
  return { canonicalTable: "pitches", canonicalId: requireString(inserted.rows[0]?.id, "Inserted pitch id"), promoted: true };
}

async function insertUnknownRoute(client: QueryClient, candidate: CandidateForPromotion, routeName: string): Promise<string> {
  const inserted = await client.query(
    `
      INSERT INTO routes (route_type, name, source_summary)
      VALUES ('unknown', $1, $2)
      RETURNING id
    `,
    [
      routeName,
      {
        promotedFromCandidateId: candidate.id,
        sourceDocumentId: candidate.sourceDocumentId,
        sourcePageId: candidate.sourcePageId ?? null,
        reason: "Created as pitch parent during promotion"
      }
    ]
  );
  return requireString(inserted.rows[0]?.id, "Inserted route id");
}

async function promoteApproach(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const target = await resolveTarget(client, candidate.payload);
  const inserted = await client.query(
    `
      INSERT INTO approaches (
        area_id,
        crag_id,
        sector_id,
        description,
        estimated_minutes
      )
      VALUES ($1, $2, $3, $4, $5)
      RETURNING id
    `,
    [
      target.areaId ?? null,
      target.cragId ?? null,
      target.sectorId ?? null,
      requireString(fieldString(candidate.payload, "description"), "Approach description"),
      fieldNumber(candidate.payload, "estimatedMinutes") ?? null
    ]
  );
  return { canonicalTable: "approaches", canonicalId: requireString(inserted.rows[0]?.id, "Inserted approach id"), promoted: true };
}

async function promoteParking(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const target = await resolveTarget(client, candidate.payload);
  const latitude = fieldNumber(candidate.payload, "latitude");
  const longitude = fieldNumber(candidate.payload, "longitude");
  const inserted = await client.query(
    `
      INSERT INTO parking_locations (
        area_id,
        crag_id,
        name,
        description,
        location
      )
      VALUES (
        $1,
        $2,
        $3,
        $4,
        CASE
          WHEN $5::double precision IS NULL OR $6::double precision IS NULL THEN NULL
          ELSE ST_SetSRID(ST_MakePoint($6::double precision, $5::double precision), 4326)::geography
        END
      )
      RETURNING id
    `,
    [
      target.areaId ?? null,
      target.cragId ?? null,
      fieldString(candidate.payload, "name") ?? null,
      fieldString(candidate.payload, "description") ?? null,
      latitude ?? null,
      longitude ?? null
    ]
  );
  return {
    canonicalTable: "parking_locations",
    canonicalId: requireString(inserted.rows[0]?.id, "Inserted parking location id"),
    promoted: true
  };
}

async function promoteAccessNote(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const target = await resolveTarget(client, candidate.payload);
  const inserted = await client.query(
    `
      INSERT INTO access_notes (
        area_id,
        crag_id,
        sector_id,
        status,
        note,
        explicitly_reviewed
      )
      VALUES ($1, $2, $3, $4, $5, true)
      RETURNING id
    `,
    [
      target.areaId ?? null,
      target.cragId ?? null,
      target.sectorId ?? null,
      requireString(fieldString(candidate.payload, "status"), "Access status"),
      requireString(fieldString(candidate.payload, "note"), "Access note")
    ]
  );
  return { canonicalTable: "access_notes", canonicalId: requireString(inserted.rows[0]?.id, "Inserted access note id"), promoted: true };
}

async function promoteHazardNote(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const target = await resolveTarget(client, candidate.payload);
  const inserted = await client.query(
    `
      INSERT INTO hazard_notes (
        area_id,
        crag_id,
        sector_id,
        route_id,
        severity,
        note,
        explicitly_reviewed
      )
      VALUES ($1, $2, $3, $4, $5, $6, true)
      RETURNING id
    `,
    [
      target.areaId ?? null,
      target.cragId ?? null,
      target.sectorId ?? null,
      target.routeId ?? null,
      requireString(fieldString(candidate.payload, "severity"), "Hazard severity"),
      requireString(fieldString(candidate.payload, "note"), "Hazard note")
    ]
  );
  return { canonicalTable: "hazard_notes", canonicalId: requireString(inserted.rows[0]?.id, "Inserted hazard note id"), promoted: true };
}

async function writeSourceCitations(client: QueryClient, candidate: CandidateForPromotion, result: PromotionResult): Promise<void> {
  for (const item of collectCandidateCitations(candidate)) {
    await client.query(
      `
        INSERT INTO source_citations (
          canonical_table,
          canonical_id,
          source_document_id,
          source_page_id,
          candidate_entity_id,
          field_name,
          source_text,
          bounding_box,
          confidence,
          source_url,
          captured_at,
          snapshot_sha256,
          content_sha256,
          semantic_sha256,
          source_locator
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
      `,
      [
        result.canonicalTable,
        result.canonicalId,
        item.citation.sourceDocumentId ?? candidate.sourceDocumentId,
        item.citation.sourcePageId ?? candidate.sourcePageId ?? null,
        candidate.id,
        item.fieldName ?? null,
        item.citation.sourceText ?? null,
        item.citation.boundingBox ?? null,
        item.citation.confidence ?? null,
        item.citation.sourceUrl ?? null,
        item.citation.capturedAt ?? null,
        item.citation.snapshotSha256 ?? null,
        item.citation.contentSha256 ?? null,
        item.citation.semanticSha256 ?? null,
        item.citation.sourceLocator ?? null
      ]
    );
  }
}

async function promoteFreshCandidate(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  switch (candidate.payload.entityType) {
    case "area":
      return promoteArea(client, candidate);
    case "crag":
      return promoteCrag(client, candidate);
    case "sector":
      return promoteSector(client, candidate);
    case "wall":
      return promoteWall(client, candidate);
    case "sport_route":
    case "boulder_problem":
    case "multipitch_route":
      return promoteRoute(client, candidate);
    case "pitch":
      return promotePitch(client, candidate);
    case "approach":
      return promoteApproach(client, candidate);
    case "parking":
      return promoteParking(client, candidate);
    case "access_note":
      return promoteAccessNote(client, candidate);
    case "hazard_note":
      return promoteHazardNote(client, candidate);
    case "topo_image":
      throw new PromotionBlockedError("Topo image promotion requires source asset storage and is not implemented yet.");
    default:
      throw new PromotionBlockedError(`Unsupported candidate entity type: ${candidate.entityType}.`);
  }
}

export async function promoteCandidate(client: QueryClient, candidate: CandidateForPromotion): Promise<PromotionResult> {
  const existing = await existingPromotion(client, candidate.id);
  if (existing) {
    return existing;
  }

  const result = await promoteFreshCandidate(client, candidate);
  await writeSourceCitations(client, candidate, result);
  return result;
}
