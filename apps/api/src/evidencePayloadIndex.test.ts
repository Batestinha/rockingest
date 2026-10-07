import assert from 'node:assert/strict';
import test from 'node:test';
import { indexCandidatePayloads } from './evidencePayloadIndex.js';

test('finding lookup preserves the first canonical match and unmatched findings', () => {
  const candidates = [
    { id: 'first', raw_payload: { name: 'EXPO!', printed: { grade: '6a', number: 12 } } },
    { id: 'duplicate', raw_payload: { printed: { number: 12, grade: '6a' }, name: 'EXPO!' } },
    { id: 'array', raw_payload: [1, 2] },
    { id: 'blank', raw_payload: null },
  ];
  const lookup = indexCandidatePayloads(candidates);
  assert.equal(lookup({ printed: { number: 12, grade: '6a' }, name: 'EXPO!' }), 'first');
  assert.equal(lookup([1, 2]), 'array');
  assert.equal(lookup([2, 1]), undefined);
  assert.equal(lookup(null), 'blank');
  assert.equal(lookup({ name: 'EXPO!', printed: { grade: '6b', number: 12 } }), undefined);
});

test('a new workspace read rebuilds its index from current payloads', () => {
  const candidates = [{ id: 'route', raw_payload: { grade: '6a' } }];
  const before = indexCandidatePayloads(candidates);
  candidates[0]!.raw_payload.grade = '6b';
  const after = indexCandidatePayloads(candidates);
  assert.equal(before({ grade: '6a' }), 'route');
  assert.equal(after({ grade: '6a' }), undefined);
  assert.equal(after({ grade: '6b' }), 'route');
});
