import unittest

from climbing_ingest_worker.review_recovery import failure_context, recovery_prompt


class ReviewRecoveryTest(unittest.TestCase):
    def diagnostic(self, **values):
        return dict(stage='validate_review', exceptionType='ReviewResponseError',
            inputSha256='a'*64, unitManifest='b'*64, unitId='c'*64,
            rule='candidate_coverage', detail='Inspect each candidate exactly once', **values)

    def test_diagnostics_survive_allocations_and_correct_the_same_unit_only(self):
        first = failure_context(self.diagnostic())
        second = failure_context(self.diagnostic(), first)
        self.assertEqual(second['failedAllocations'], 2)
        args = dict(input_sha256='a'*64, unit_manifest='b'*64, unit_id='c'*64)
        self.assertIn('Inspect each candidate exactly once', recovery_prompt(second, **args))
        for key in args:
            self.assertEqual(recovery_prompt(second, **{**args, key: 'd'*64}), '')
        self.assertEqual(recovery_prompt(second, input_sha256='a'*64), '')

    def test_changed_evidence_resets_the_failure_history(self):
        previous = failure_context(self.diagnostic())
        changed = {**self.diagnostic(), 'inputSha256': 'd'*64}
        self.assertEqual(failure_context(changed, previous)['failedAllocations'], 1)

    def test_provider_errors_and_unbounded_or_unrelated_data_are_not_retained(self):
        diagnostic = self.diagnostic(providerOutput='private-output')
        result = failure_context({**diagnostic, 'detail': 'x'*10000})
        self.assertEqual(len(result['detail']), 300)
        self.assertNotIn('private-output', str(result))
        for change in ({'stage': 'codex_exec'}, {'exceptionType': 'RuntimeError'}, {'inputSha256': 'bad'}):
            self.assertIsNone(failure_context({**diagnostic, **change}))

    def test_whole_page_feedback_cannot_leak_into_a_partition(self):
        result = failure_context({**self.diagnostic(), 'unitManifest': None, 'unitId': None})
        self.assertTrue(recovery_prompt(result, input_sha256='a'*64))
        self.assertEqual(recovery_prompt(result, input_sha256='a'*64,
            unit_manifest='b'*64, unit_id='c'*64), '')
