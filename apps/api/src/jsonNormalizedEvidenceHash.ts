import { createHash } from 'node:crypto';

/** Same digest as evidenceHash(JSON.parse(JSON.stringify(value))) for JSON
 * evidence and database values, without cloning the complete review set or
 * constructing its complete canonical string. */
export function jsonNormalizedEvidenceHash(value: unknown): string {
  const hash = createHash('sha256');
  const ancestors = new Set<object>();
  let chunks: string[] = [], length = 0;
  const write = (token: string) => {
    chunks.push(token); length += token.length;
    if (length >= 65536) { hash.update(chunks.join('')); chunks = []; length = 0; }
  };
  const normalize = (item: unknown, key: string): unknown => {
    if (item !== null && (typeof item === 'object' || typeof item === 'bigint')) {
      const toJSON = (item as {toJSON?: unknown}).toJSON;
      if (typeof toJSON === 'function') item = toJSON.call(item, key);
    }
    if (item instanceof Number || item instanceof String || item instanceof Boolean) item = item.valueOf();
    return item;
  };
  const omitted = (item: unknown) => item === undefined || typeof item === 'function' || typeof item === 'symbol';
  const encode = (item: unknown): void => {
    if (item === null || typeof item !== 'object') {
      const encoded = JSON.stringify(item);
      if (encoded === undefined) throw new TypeError('Evidence has no JSON representation');
      write(encoded); return;
    }
    if (ancestors.has(item)) throw new TypeError('Circular evidence has no JSON representation');
    ancestors.add(item);
    try {
      if (Array.isArray(item)) {
        write('[');
        for (let index = 0; index < item.length; index++) {
          if (index) write(',');
          const child = normalize(item[index], String(index));
          encode(omitted(child) ? null : child);
        }
        write(']');
      } else {
        write('{'); let separator = '';
        for (const key of Object.keys(item).sort()) {
          const child = normalize((item as Record<string, unknown>)[key], key);
          if (omitted(child)) continue;
          write(separator); write(JSON.stringify(key)); write(':'); encode(child); separator = ',';
        }
        write('}');
      }
    } finally { ancestors.delete(item); }
  };
  encode(normalize(value, ''));
  if (chunks.length) hash.update(chunks.join(''));
  return hash.digest('hex');
}
