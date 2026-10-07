/**
 * Canonical JSON shared with catalog.canonical_json(jsonb).
 * PostgreSQL jsonb normalizes numbers before hashing, so exponent notation is
 * expanded here too. Keys use PostgreSQL C/UTF-8 scalar order and arrays retain
 * order.
 */
export function canonicalJson(value: unknown): string {
  const serialized = serialize(value, false);
  if (serialized === undefined) throw new TypeError("value is not representable as JSON");
  return serialized;
}

function serialize(value: unknown, arrayEntry: boolean): string | undefined {
  if (value === null) return "null";
  if (typeof value === "string") {
    assertUnicodeScalarString(value);
    return JSON.stringify(value);
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") return canonicalNumber(value);
  if (typeof value === "undefined" || typeof value === "function" || typeof value === "symbol") {
    return arrayEntry ? "null" : undefined;
  }
  if (typeof value === "bigint") throw new TypeError("bigint is not representable as JSON");
  if (Array.isArray(value)) {
    return `[${value.map((entry) => serialize(entry, true) ?? "null").join(",")}]`;
  }
  if (typeof value === "object") {
    const toJSON = (value as { toJSON?: unknown }).toJSON;
    if (typeof toJSON === "function") return serialize(toJSON.call(value), arrayEntry);
    const entries = Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => compareUnicodeScalars(left, right))
      .flatMap(([key, entry]) => {
        assertUnicodeScalarString(key);
        const serialized = serialize(entry, false);
        return serialized === undefined ? [] : [[JSON.stringify(key), serialized] as const];
      });
    return `{${entries.map(([key, entry]) => `${key}:${entry}`).join(",")}}`;
  }
  return undefined;
}

function compareUnicodeScalars(left: string, right: string): number {
  const leftPoints = [...left].map((value) => value.codePointAt(0)!);
  const rightPoints = [...right].map((value) => value.codePointAt(0)!);
  const length = Math.min(leftPoints.length, rightPoints.length);
  for (let index = 0; index < length; index += 1) {
    const difference = leftPoints[index]! - rightPoints[index]!;
    if (difference !== 0) return difference;
  }
  return leftPoints.length - rightPoints.length;
}

function assertUnicodeScalarString(value: string): void {
  for (let index = 0; index < value.length; index += 1) {
    const unit = value.charCodeAt(index);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) {
        throw new TypeError("unpaired surrogate is not valid UTF-8 JSON");
      }
      index += 1;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) {
      throw new TypeError("unpaired surrogate is not valid UTF-8 JSON");
    }
  }
}

function canonicalNumber(value: number): string {
  if (!Number.isFinite(value)) throw new TypeError("non-finite number is not valid JSON");
  if (Object.is(value, -0)) return "0";
  const text = String(value);
  const exponentIndex = text.search(/[eE]/u);
  if (exponentIndex < 0) return text;
  const coefficient = text.slice(0, exponentIndex);
  const exponent = Number(text.slice(exponentIndex + 1));
  const negative = coefficient.startsWith("-");
  const unsigned = negative ? coefficient.slice(1) : coefficient;
  const decimalIndex = unsigned.indexOf(".");
  const integerDigits = decimalIndex < 0 ? unsigned.length : decimalIndex;
  const digits = unsigned.replace(".", "");
  const targetDecimalIndex = integerDigits + exponent;
  let expanded: string;
  if (targetDecimalIndex <= 0) {
    expanded = `0.${"0".repeat(-targetDecimalIndex)}${digits}`;
  } else if (targetDecimalIndex >= digits.length) {
    expanded = `${digits}${"0".repeat(targetDecimalIndex - digits.length)}`;
  } else {
    expanded = `${digits.slice(0, targetDecimalIndex)}.${digits.slice(targetDecimalIndex)}`;
  }
  return negative ? `-${expanded}` : expanded;
}
