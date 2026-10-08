import unittest
from types import SimpleNamespace
from climbing_web_capture.attachment_relevance import classify_attachment, excluded_pdf_link


class AttachmentRelevanceTests(unittest.TestCase):
    def classify(self, **changes):
        values={'url':'https://cdn.example/a8b7.pdf','page_url':'https://example.test/sectores/sea-wall',
                'page_title':'Sea wall | Climbing website'}
        return classify_attachment(**{**values,**changes})

    def test_opaque_scanned_topo_uses_specific_link_context(self):
        result=self.classify(link_text='PDF',context='Guia de escalada e croquis do sector')
        self.assertEqual(result['decision'],'ingest')
        self.assertIn('climbing_link_context',result['signals'])

    def test_pdf_content_can_identify_a_guide_without_descriptive_filename(self):
        self.assertEqual(self.classify(page_url='https://example.test/history',link_text='Download',
            pdf_excerpt='ESCALADAS NAS ARRIBAS DO CABO DA ROCA')['decision'],'ingest')

    def test_coastal_anchor_safety_document_is_relevant(self):
        self.assertEqual(self.classify(url='https://uiaa.example/ClimbingAnchors_Update.pdf',
            page_url='https://example.test/anchors')['decision'],'ingest')

    def test_general_flora_book_is_not_admitted_by_climbing_site_branding(self):
        result=self.classify(url='https://plants.example/Lista_Vermelha_Flora_Vascular.pdf',
            page_url='https://example.test/restrictions',link_text='Lista Vermelha',
            context='Climbing restrictions protect endangered plants',pdf_excerpt='Flora vascular de Portugal')
        self.assertEqual(result['decision'],'reference_only')
        self.assertEqual(result['reason'],'general_reference_not_a_climbing_source')

    def test_local_climbing_access_notice_can_reference_protected_plants(self):
        self.assertEqual(self.classify(link_text='Climbing access restrictions for protected flora',
            pdf_title='Flora vascular protection notice')['decision'],'ingest')

    def test_site_identity_and_generic_download_do_not_establish_relevance(self):
        self.assertEqual(self.classify(link_text='Download PDF')['decision'],'reference_only')
        self.assertEqual(self.classify(page_url='https://example.test/',page_title='Climbing guide website')['decision'],'reference_only')

    def test_administrative_and_navigation_links_do_not_inherit_page_relevance(self):
        self.assertEqual(self.classify(link_text='Climbing club privacy policy',
            context='Climbing topo guide')['decision'],'reference_only')
        self.assertEqual(self.classify(link_text='Climbing newsletter',placement='navigation')['decision'],'reference_only')

    def test_french_and_portuguese_topo_link_labels(self):
        for label in ['Topo de escalada','Guide d’escalade','Croquis das vias']:
            with self.subTest(label=label):
                self.assertEqual(self.classify(link_text=label)['decision'],'ingest')

    def test_negative_link_evidence_avoids_download_but_opaque_topos_remain_inspectable(self):
        page=SimpleNamespace(normalized_url='https://climbing.test/guide',title='Climbing guide')
        link={'kind':'document','url':'https://climbing.test/a1b2.pdf','text':'Red list of vascular flora'}
        self.assertEqual(excluded_pdf_link(page,link)['inspection'],'excluded_before_download')
        self.assertIsNone(excluded_pdf_link(page,{**link,'text':'Download'}))
        self.assertIsNone(excluded_pdf_link(page,{**link,'text':'Climbing access restrictions for protected flora'}))


if __name__=='__main__':unittest.main()
