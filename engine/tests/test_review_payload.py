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
    def test_workspace_sql_trims_only_unread_citation_parts(self):
        self.assertEqual(views.citation_sql('f.citation'),
                         "(f.citation #- '{locator,subject}' #- '{locator,originalCitation,locator,subject}')")
        self.assertTrue(views.citation_sql('e.citation', summary=True).endswith("#- '{locator,originalCitation}')"),
                        'a summary locates nothing, so it needs no original citation')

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

    def test_summary_defers_quotes_without_changing_values_hashes_or_page_membership(self):
        primary = citation()
        support = {**citation(), 'pageId': 'other'}
        fact = {'key': 'f', 'value': {'grade': '6a'}, 'factSha256': 'f' * 64,
                'citation': primary, 'supportingCitations': [primary, support, support],
                'reviewPageIds': ['p', 'other'], 'delivery': {'revision': 3, 'visibility': 'MEMBERS', 'revisionId': 'saved'}}
        api.review_payload({'scope': 'summary', 'subjects': [{'facts': [fact]}]}, compact=True)
        self.assertEqual(fact['value'], {'grade': '6a'})
        self.assertEqual(fact['factSha256'], 'f' * 64)
        self.assertEqual(fact['citation']['evidenceSha256'], 'e' * 64)
        self.assertEqual(fact['citation']['sourceText'], '')
        self.assertEqual(fact['citation']['locator'], {})
        self.assertEqual(fact['deliverySummary'], {'revision': 3, 'visibility': 'MEMBERS'})
        self.assertNotIn('delivery', fact)
        self.assertNotIn('supportingCitations', fact)
        self.assertEqual(fact['evidencePageIds'], ['p', 'other'])
        self.assertEqual(fact['reviewPageIds'], ['p', 'other'])
        self.assertEqual(primary['sourceText'], 'Sentence', 'stored evidence must remain intact')
        detail = api.review_payload({'subjects': [{'facts': [{'citation': primary, 'supportingCitations': [support]}]}]})
        self.assertEqual(detail['subjects'][0]['facts'][0]['citation']['sourceText'], 'Sentence')

    def test_existing_summary_clients_keep_their_strict_response_shape(self):
        fact = {'citation': citation(), 'supportingCitations': [citation()]}
        api.review_payload({'scope': 'summary', 'subjects': [{'facts': [fact]}]})
        self.assertEqual(fact['citation']['sourceText'], 'Sentence')
        self.assertIn('supportingCitations', fact)
        self.assertNotIn('evidencePageIds', fact)
        self.assertNotIn('deliverySummary', fact)

    def test_direct_serialization_matches_the_framework_encoding(self):
        self.assertEqual(api.json_default(datetime(2026, 10, 31, 2, 0, tzinfo=timezone.utc)), '2026-10-31T02:00:00+00:00')
        self.assertEqual(api.json_default(Decimal('3')), 3)
        self.assertEqual(api.json_default(Decimal('2.5')), 2.5)


if __name__ == '__main__':
    unittest.main()
