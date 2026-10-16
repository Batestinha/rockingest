import copy
import unittest

from rockingest_engine import source_retrieval


def anchor(identifier,text,kind='text'):
    return {'id':identifier,'kind':kind,'text':text,'pageId':identifier,'headings':[]}


class OriginalSourceRetrievalTests(unittest.TestCase):
    def test_retrieves_original_cross_article_context_without_promoting_it_to_target(self):
        target=anchor('target','Moedinhas is shown on this image.','image')
        local=anchor('local','This boulder is Moedinhas.')
        other=anchor('other','Moedinhas belongs to the Meca sector. The grade is not yet confirmed.')
        packet={'targets':['target'],'anchors':[target,local]};before=copy.deepcopy(packet)
        result=source_retrieval.enrich(packet,[other,anchor('unrelated','Unrelated history.')])
        self.assertIn(other,result['anchors'])
        self.assertEqual(result['targets'],['target'])
        self.assertEqual(packet,before)
        self.assertNotIn('unrelated',[a['id'] for a in result['anchors']])

    def test_cited_context_survives_tight_budget_without_truncating_qualifiers(self):
        cited=anchor('cited','Full cited source paragraph. '*30)
        packet={'targets':['target'],'anchors':[anchor('target','Alica','image'),cited]}
        graph={'entities':[{'name':'Alica','label':'','evidence':['cited'],'definitionEvidence':['cited']}]}
        result=source_retrieval.enrich(packet,[anchor('new','Alica has another name.')],graph=graph,maximum=100)
        self.assertIn(cited,result['anchors'])
        self.assertEqual(result['targets'],packet['targets'])

    def test_accented_identity_matches_original_text_without_rewriting_it(self):
        packet={'targets':['t'],'anchors':[anchor('t','Baía Mexilhoeiro')]}
        source=anchor('context','A Baia do Mexilhoeiro has access restrictions.')
        result=source_retrieval.enrich(packet,[source])
        self.assertIn(source,result['anchors'])


if __name__=='__main__':unittest.main()
