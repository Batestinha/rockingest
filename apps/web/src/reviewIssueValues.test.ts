import { expect, test } from 'vitest';
import { editableReviewFact, reviewFactEditorValue } from './reviewIssueValues.js';

test('source repair expectations cannot be offered as a native fact correction', () => {
  const evidence = { expectedFact: { entityType: 'boulder_problem', displayName: '?', sourceText: '1 ? 6a' } };
  expect(editableReviewFact(evidence)).toBeUndefined();
  const candidate = { entityType: 'boulder_problem', name: { value: '?', citation: { sourceText: '1 ? 6a' } } };
  const value = reviewFactEditorValue(evidence, evidence, candidate);
  expect(value?.entityType).toBe('boulder_problem');
  expect(value && 'name' in value && value.name?.citation?.sourceText).toBe('1 ? 6a');
  expect(reviewFactEditorValue(evidence, evidence, undefined)).toBeUndefined();
});

test('a valid native correction retains its field citations', () => {
  const suggestion = { entityType: 'sector', name: { value: 'North wall', citation: { sourceText: 'North wall' } } };
  expect(editableReviewFact(suggestion)).toEqual(suggestion);
  expect(reviewFactEditorValue(suggestion, undefined, undefined)).toEqual(suggestion);
});
