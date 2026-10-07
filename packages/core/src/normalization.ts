const FRENCH_SPORT_GRADES = [
  "1",
  "2",
  "3",
  "4a",
  "4b",
  "4c",
  "5a",
  "5b",
  "5c",
  "6a",
  "6a+",
  "6b",
  "6b+",
  "6c",
  "6c+",
  "7a",
  "7a+",
  "7b",
  "7b+",
  "7c",
  "7c+",
  "8a",
  "8a+",
  "8b",
  "8b+",
  "8c",
  "8c+",
  "9a",
  "9a+",
  "9b",
  "9b+",
  "9c"
] as const;

const FONT_BOULDER_GRADES = [
  "1",
  "2",
  "3",
  "4",
  "4+",
  "5",
  "5+",
  "6A",
  "6A+",
  "6B",
  "6B+",
  "6C",
  "6C+",
  "7A",
  "7A+",
  "7B",
  "7B+",
  "7C",
  "7C+",
  "8A",
  "8A+",
  "8B",
  "8B+",
  "8C",
  "8C+",
  "9A"
] as const;

export type GradeNormalization =
  | {
      kind: "grade";
      raw: string;
      system: "french_sport" | "font_boulder" | "hueco_boulder";
      normalized: string;
      confidence: number;
    }
  | {
      kind: "unrecognized";
      raw: string;
      reason: string;
      confidence: number;
    };

export function normalizeFrenchSportGrade(raw: string): GradeNormalization {
  const candidate = raw.trim().toLowerCase().replace(/\s+/g, "");
  const normalized = candidate.replace(/^fr[:\s-]*/i, "");

  if ((FRENCH_SPORT_GRADES as readonly string[]).includes(normalized)) {
    return {
      kind: "grade",
      raw,
      system: "french_sport",
      normalized,
      confidence: 0.98
    };
  }

  return {
    kind: "unrecognized",
    raw,
    reason: "Not a recognized French sport grade",
    confidence: 0.2
  };
}

export function normalizeFontGrade(raw: string): GradeNormalization {
  const candidate = raw.trim().replace(/\s+/g, "");
  const normalized = candidate.replace(/^font[:\s-]*/i, "").toUpperCase();

  if ((FONT_BOULDER_GRADES as readonly string[]).includes(normalized)) {
    return {
      kind: "grade",
      raw,
      system: "font_boulder",
      normalized,
      confidence: 0.98
    };
  }

  return {
    kind: "unrecognized",
    raw,
    reason: "Not a recognized Font boulder grade",
    confidence: 0.2
  };
}

export function normalizeHuecoGrade(raw: string): GradeNormalization {
  const normalized = raw.trim().replace(/^hueco\s*[:\s-]\s*/iu, "").toUpperCase();
  if (/^V(?:B|[0-9]|1[0-7])[+-]?$/u.test(normalized)) {
    return { kind: "grade", raw, system: "hueco_boulder", normalized, confidence: 0.98 };
  }
  return { kind: "unrecognized", raw, reason: "Not a recognized explicit Hueco boulder grade", confidence: 0.2 };
}

export function normalizeLengthMeters(raw: string): { raw: string; meters?: number; confidence: number } {
  const trimmed = raw.trim();
  const match = trimmed.match(/(?<value>\d+(?:[.,]\d+)?)\s*(?<unit>m|meter|meters|metre|metres|ft|feet|foot)\b/i);
  if (!match?.groups) {
    return { raw, confidence: 0.1 };
  }

  const rawValue = match.groups.value;
  const rawUnit = match.groups.unit;
  if (!rawValue || !rawUnit) {
    return { raw, confidence: 0.1 };
  }

  const value = Number.parseFloat(rawValue.replace(",", "."));
  if (!Number.isFinite(value)) {
    return { raw, confidence: 0.1 };
  }

  const unit = rawUnit.toLowerCase();
  const meters = unit.startsWith("f") ? value * 0.3048 : value;
  return { raw, meters: Number(meters.toFixed(2)), confidence: 0.9 };
}

export function normalizeAspectDegrees(raw: string): { raw: string; degrees?: number; confidence: number } {
  const aspect = raw.trim().toUpperCase();
  const map: Record<string, number> = {
    N: 0,
    NE: 45,
    E: 90,
    SE: 135,
    S: 180,
    SW: 225,
    W: 270,
    NW: 315
  };

  const mappedDegrees = map[aspect];
  if (mappedDegrees !== undefined) {
    return { raw, degrees: mappedDegrees, confidence: 0.95 };
  }

  const numeric = Number.parseInt(aspect, 10);
  if (Number.isFinite(numeric) && numeric >= 0 && numeric <= 359) {
    return { raw, degrees: numeric, confidence: 0.85 };
  }

  return { raw, confidence: 0.1 };
}
