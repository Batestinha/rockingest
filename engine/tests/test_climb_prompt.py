"""The native request is scoped; its retained graph and checks are not rewritten."""
import copy
import unittest

from rockingest_engine import interpretation as engine
from test_interpretation_v2 import sample

POLICY='climb-original-evidence-view-v1'


class ClimbPromptTests(unittest.TestCase):
    def fixture(self):
        packet,graph=sample()
        for n in range(20):
            ref='other'+str(n)
            packet['targets'].append(ref)
            packet['anchors'].append({**packet['anchors'][0],'id':ref,'pageId':ref,
                'text':'A complete unrelated catalogue entry. '*100})
            graph['entities'].append({**graph['entities'][1],'id':ref,'name':ref,'parentId':None,'evidence':[ref]})
            graph['claims'].append({**graph['claims'][0],'id':'grade-'+ref,'subjectId':ref,'evidence':[ref]})
            graph['coverage'].append({'anchorId':ref,'classification':'represented','claimIds':['grade-'+ref],
                'featureIds':[],'reason':'Synthetic unrelated entry'})
        data={'climbPromptPolicy':POLICY,'scope':['entity:3','entity:c'],'targets':['entity:3'],
              'climbContext':{'policy':'climb-context-work-v1','climbId':'climb','targets':['entity:3'],'evidence':['t1']},
              'findings':[]}
        return packet,graph,data

    def view(self,packet,graph,data):
        self.assertTrue(callable(getattr(engine,'prompt_view',None)),
                        'A one-climb request must not transport every unrelated source record')
        return engine.prompt_view(packet,graph,data)

    def test_one_climb_keeps_its_rock_and_exact_evidence_without_unrelated_bodies(self):
        packet,graph,data=self.fixture();before=copy.deepcopy((packet,graph,data))
        source,candidate,manifest=self.view(packet,graph,data)
        self.assertEqual({e['id'] for e in candidate['entities']},{'3','c'})
        self.assertEqual(candidate['claims'],graph['claims'][:1])
        self.assertEqual(source['anchors'],engine.prompt_packet(packet,False)['anchors'][:1])
        self.assertEqual(source['targets'],['t1'])
        self.assertEqual(manifest['policy'],POLICY)
        self.assertEqual(len(manifest['otherEntities']),20)
        self.assertEqual((packet,graph,data),before)

    def test_a_coverage_check_still_gets_every_record_on_its_complete_original(self):
        packet,graph,data=self.fixture()
        graph['entities'][2]['evidence']=['t1'];graph['claims'][1]['evidence']=['t1']
        graph['coverage'][0]['claimIds'].append(graph['claims'][1]['id'])
        data.update(scope=['coverage:t1'],targets=['coverage:t1'])
        source,candidate,_=self.view(packet,graph,data)
        self.assertIn(graph['entities'][2],candidate['entities'])
        self.assertIn(graph['claims'][1],candidate['claims'])
        self.assertIn(graph['coverage'][0],candidate['coverage'])
        self.assertEqual(source['anchors'][0]['text'],packet['anchors'][0]['text'])

    def test_requested_comparison_originals_and_alternative_qualifiers_survive(self):
        packet,graph,data=self.fixture()
        photo={'id':'i0123456789abcde','kind':'image','pageId':'photo','imageSha256':'a'*64,'width':400,'height':600}
        packet['anchors'].append(photo);packet['identityImageAttachments']=[photo['id']]
        packet['anchors'].append({'id':'qualifier','kind':'text','pageId':'elsewhere',
            'text':'The alternate grade applies only to the sit start; access is prohibited during nesting.'})
        graph['claims'][0]['alternatives']=[{'value':'7a','evidence':['qualifier'],'reason':'Separate sit start'}]
        data['findings']=[{'target':'entity:3','evidence':['t1'],
            'reason':'Inspect original i0123456789abcde','resolution':'Check the actual physical boulder.'}]
        source,candidate,_=self.view(packet,graph,data)
        self.assertEqual(source['imageAttachments'],engine.prompt_packet(packet,False)['imageAttachments'])
        self.assertEqual({a['id'] for a in source['anchors']},{'t1','qualifier',photo['id']})
        self.assertEqual(candidate['claims'][0]['alternatives'],graph['claims'][0]['alternatives'])

    def test_old_paid_requests_global_findings_and_unknown_scopes_keep_full_input(self):
        for change in ({'climbPromptPolicy':None},{'scope':['entity:missing']},
                       {'findings':[{'target':'graph','reason':'A global inconsistency'}]}):
            with self.subTest(change=change):
                packet,graph,data=self.fixture();data.update(change)
                source,candidate,manifest=self.view(packet,graph,data)
                self.assertEqual(source,engine.prompt_packet(packet,False))
                self.assertEqual(candidate,graph)
                self.assertIsNone(manifest)

    def test_comparison_original_and_adjacent_complete_rows_are_retained(self):
        packet,graph,data=self.fixture()
        packet['anchors'][0].update(pageId='page',blockOrdinal=2)
        packet['anchors'] += [
            {'id':'before','kind':'text','pageId':'page','blockOrdinal':1,'text':'Complete preceding qualifier.'},
            {'id':'after','kind':'text','pageId':'page','blockOrdinal':3,'text':'Complete following restriction.'},
            {'id':'comparison','kind':'text','pageId':'another','text':'The complete comparison original.'}]
        packet['identityComparisons']={'questions':[{'target':'entity:3','candidates':[
            {'key':'candidate','sourceAnchors':['comparison']}]}]}
        source,_,_=self.view(packet,graph,data)
        self.assertEqual({a['id'] for a in source['anchors']},{'t1','before','after','comparison'})
        originals={a['id']:a for a in packet['anchors']}
        self.assertTrue(all(a['text']==originals[a['id']]['text'] for a in source['anchors']))
