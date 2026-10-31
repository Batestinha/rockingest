import unittest
from datetime import datetime, timezone
from decimal import Decimal

from rockingest_engine import api, views


def citation():
    original = {'pageId': 'p', 'sourceText': 'Whole block', 'locator': {'sourceBlock': 'b', 'subject': {'citation': {}}}}
    return {'pageId': 'p', 'pageNumber': 3, 'sourceText': 'Sentence', 'imageUrl': None, 'evidenceSha256': 'e' * 64,
            'locator': {'evidenceKind': 'visual', 'region': {'x': 0, 'y': 0, 'width': 1, 'height': 1},
                        'sectionHeading': 'Access', 'subject': {'name': 'S', 'citation': {}},
                        'originalCitation': original, 'contextCitations': [original], 'anchorId': 't1'}}


class ReviewPayloadTests(unittest.TestCase):
    def test_workspace_rows_drop_only_the_embedded_subject(self):
        slim = views.without_subject(citation())
        self.assertNotIn('subject', slim['locator'])
        self.assertNotIn('subject', slim['locator']['originalCitation']['locator'])
        self.assertEqual(slim['locator']['contextCitations'], citation()['locator']['contextCitations'])
        self.assertEqual({k: v for k, v in slim.items() if k != 'locator'},
                         {k: v for k, v in citation().items() if k != 'locator'})

    def test_review_payload_keeps_only_what_the_ui_reads(self):
        # Production 2026-10-31: provenance copies made Cabo's review 247 MB.
        fact = {'citation': citation(), 'supportingCitations': [citation()]}
        payload = api.review_payload({'subjects': [{'facts': [fact]}]})
        for cite in [fact['citation'], *fact['supportingCitations']]:
            self.assertEqual(cite['locator'], {'evidenceKind': 'visual', 'sectionHeading': 'Access'})
            self.assertEqual(cite['evidenceSha256'], 'e' * 64, 'decisions send the evidence hash back')
        self.assertIs(payload['subjects'][0]['facts'][0], fact)
        ordering = views.review_citation_display(citation())
        self.assertIn('region', ordering['locator'], 'subject ordering reads verified regions')

    def test_direct_serialization_matches_the_framework_encoding(self):
        self.assertEqual(api.json_default(datetime(2026, 10, 31, 2, 0, tzinfo=timezone.utc)), '2026-10-31T02:00:00+00:00')
        self.assertEqual(api.json_default(Decimal('3')), 3)
        self.assertEqual(api.json_default(Decimal('2.5')), 2.5)


if __name__ == '__main__':
    unittest.main()
