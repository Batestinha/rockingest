import assert from 'node:assert/strict';
import { test } from 'node:test';
import { evidenceHash } from './evidenceReviewStore.js';
import { jsonNormalizedEvidenceHash } from './jsonNormalizedEvidenceHash.js';

const cases: Array<[string, unknown]> = [
  ['database dates and omitted properties', {created_at: new Date('2026-09-29T00:00:00Z'), missing: undefined,
    run: {lease_expires_at: null, status: 'processing'}}],
  ['source strings, Unicode and numeric keys', {'10': 'EXPO!', '2': '6A+', route: 'Variante 1.b · Baía 🧗',
    lone: '\ud800', zero: -0, empty: '', truth: false}],
  ['array holes and values normalized to null', [undefined, , null, NaN, Infinity, -Infinity, Symbol('value'), () => 0]],
  ['nested source evidence', {z: [1, {b: [false, 'V+', {d: null, a: 'printed'}], a: []}], a: {}}],
  ['repeated references are valid', (() => { const row = {name: '?', number: '1.b'}; return {rows: [row, row], issue: row}; })()],
  ['JSON representations', {bytes: Buffer.from([1, 2, 3]), number: new Number(2), text: new String('source'),
    flag: new Boolean(false), converted: {toJSON: (key: string) => ({key, value: 'printed'})}}],
  ['tokens spanning output chunks', {z: 'é🧗'.repeat(50000), a: Array.from({length: 10000}, (_,i) => ({n: i, text: `route ${i}`}))}]
];
for (const [name, value] of cases) test(`retains the existing review digest: ${name}`, () => {
  assert.equal(jsonNormalizedEvidenceHash(value), evidenceHash(JSON.parse(JSON.stringify(value))));
});
test('unsupported root values, BigInt and circular references still fail', () => {
  const circular: Record<string, unknown> = {}; circular.self = circular;
  for (const value of [undefined, () => 0, Symbol('value'), 1n, circular]) assert.throws(() => jsonNormalizedEvidenceHash(value));
});
