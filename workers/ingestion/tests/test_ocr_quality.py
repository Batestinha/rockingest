import unittest

from climbing_ingest_worker.ocr_quality import attempt_fingerprint, validate_improvement_results


class OcrQualityTests(unittest.TestCase):
    def test_effective_attempt_rejects_run_id_relabeling(self):
        values=dict(crop_sha256='a'*64,recipe='contrast_psm6',source_page_id='page',region_id='region',ocr_stack_sha256='b'*64)
        first,effective=attempt_fingerprint(**values)
        second,_=attempt_fingerprint(**values)
        self.assertEqual(first,second)
        self.assertEqual(effective['effectiveRecipe']['preprocessing'],'contrast')
        self.assertNotIn('runId',effective)

    def test_receipt_needs_failure_change_and_independent_regressions(self):
        validate_improvement_results(baseline={'passed':False},replacement={'passed':True,'changedEvidence':True},
          regression={'positivePassed':True,'negativePassed':True,'triggerSourceDocumentId':'a','heldOutSourceDocumentIds':['b','c']})
        bad=[
          ({'passed':True},{'passed':True,'changedEvidence':True},{'positivePassed':True,'negativePassed':True}),
          ({'passed':False},{'passed':True,'changedEvidence':False},{'positivePassed':True,'negativePassed':True}),
          ({'passed':False},{'passed':True,'changedEvidence':True},{'positivePassed':True,'negativePassed':False}),
          ({'passed':False},{'passed':True,'changedEvidence':True},{'positivePassed':True,'negativePassed':True,'triggerSourceDocumentId':'a','heldOutSourceDocumentIds':['a']})]
        for baseline,replacement,regression in bad:
            with self.assertRaises(ValueError):validate_improvement_results(baseline=baseline,replacement=replacement,regression=regression)


if __name__=='__main__':unittest.main()
